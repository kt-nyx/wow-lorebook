"""Source-first research into a place's character, with separate safety checking.

The source role shares the run's capture service but starts a fresh conversation.
The checked guide opening is authority for applicability and safety, not its
descriptive reading list. Only the independent checker receives that dossier.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pipeline.research.guide_aag_contracts import (
    DescriptiveResearchPackageV4,
    PlaceResearchAssessmentV1,
    PlaceResearchProposalV1,
    _gaps,
    phase_origin,
)
from pipeline.research.guide_authoring import WriterGap
from pipeline.research.guide_delivery import (
    merge_original_records,
    packet_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_descriptive import _frame
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest
from pipeline.research.visual_evidence import (
    image_attachments,
    image_delivery_from_operation,
    resolve_image_witnesses,
    validate_visual_bundle,
    validate_visual_observations,
)

PLACE_RESEARCH_BASE_POLICY = """Use only actually delivered original evidence.
Source handles and search snippets are discovery leads, not factual support.
Distinguish source facts from supported interpretation; preserve their scope.
Return the requested structured research result, with uncertainty stated honestly."""

PLACE_RESEARCH_POLICY = "place_character_research.v1"
PLACE_RESEARCH_INSTRUCTION = """Research what kind of place this is and what it is like,
for someone who has never been there. Start with coherent original place sources
and follow useful descriptive leads. Establish a supported understanding of the
whole subject, including meaningful variation and limits. Explain why the evidence
is representative; separately true facts about unrelated sites are not enough.
Several local observations may support a wider understanding when their connection
and scope are justified. There is no required mood, feature, category or note count.

Return research knowledge for a descriptive writer, not a caption or sentence plan.
The understanding explains the place's character and connects its observations.
Choose relevant support, including useful meaning in the original passages beyond
your note paraphrases. Read passages in context before choosing exact safe excerpts.
Describe the place rather than explaining historical changes, current events or
local plots. The supplied incarnation identifies the requested version; its label
is not the descriptive thesis. Essential identity can matter without a biography.
Supported impressions may interpret circumstances; literal sights, sounds, smells,
weather and magic require evidence. Keep local or conditional evidence qualified.

Use ordinary source tools; cached material becomes evidence only when delivered.
For each note supply exact evidence_spans: start/end offsets WITHIN its delivered
original, with text matching that span, plus spatial_scope. understanding references
the notes supporting its account and explains representative_basis and scope_limits.
Retain useful limitations. If no supported understanding is available, return null
with a focused material writer_gap at /at_a_glance/text. Qualified visual observations
may use supplied images/applicabilities only; without images return an empty list.
The independent checker separately judges exact local opening and spoiler safety.
When descriptive_reconsideration is present, address its concrete feedback using
retained place evidence before focused new reads; prior wording is not evidence."""

PLACE_CHECK_INSTRUCTION = """Independently check this exact place research against the
delivered original parents, qualified pixels when supplied, and complete private
frame. Decide each note's factual support, whole attached excerpt meaning, scope,
incarnation and local spoiler safety. Exact matching alone does not approve meaning.
Do not rewrite notes or silently replace rejected evidence. When useful, identify
safe narrower source spans as repair feedback while retaining the rejection.

Decide the understanding itself: does the supplied evidence support this account of
what kind of place the whole subject is? Judge the surviving approved support, not
private significance you could add yourself. Local illustrations may cumulatively
represent a place when the proposed connection is justified; a collection of true
separate sights is insufficient. No fixed mood, category, feature count or universal
source sentence is required. Reject an understanding that loses necessary support.

Return descriptive_adequacy sufficient, limited or unusable and explain why. Limited
means an approved useful understanding with honest source limits, not a preferred
adjective or missing second feature. Unusable means there is no approved useful
understanding. Keep adequacy separate from literal correctness. Return exact supplied
proposal_sha256/frame_sha256. Decide understanding only when present, otherwise null.
Cite actual delivered text witnesses and separately approved visual observation IDs.
Preserve source-owner gaps verbatim or omit unchanged ones; use distinct keys for
additional findings. Material gaps concern /at_a_glance/text."""


PLACE_RESEARCH_POLICY_V2 = "place_character_research.v2"
PLACE_RESEARCH_INSTRUCTION_V2 = """Research the environmental character of this place for someone who has
never been there: what kind of setting it is, what it is like, and how its
qualities fit together. Start from coherent original place sources and follow
useful descriptive leads. A connected account of chronology, who controls
settlements, or where separate sites lie does not by itself establish that
picture. Inhabitants and traces of history can contribute through the character
they give the place. No fixed mood, feature, category or note count is required.

Establish a supported understanding of the whole subject, including meaningful
variation and limits. Explain why the observations are representative. Several
local observations may cumulatively support that understanding when their scope
and connection are justified; no single universal source sentence is required.
This is research knowledge, not a caption, sentence plan or inventory of safe facts.
Choose enough applicable descriptive support to make the setting intelligible.
Read passages in context, then select focused excerpts carrying useful setting
meaning and its necessary qualifications. Incidental chronology, control or
locator clauses need not reach the writer merely because they are true.
Supported qualitative interpretation need not repeat a source adjective; literal
physical or sensory claims require evidence. Absence of sensory facts or images
alone is not inadequate research. State honest limitations without inventing detail.

Use search_sources and ordinary reads to look for relevant already captured
articles before wiki acquisition. Acquire further sources when the existing
captures do not answer the descriptive question. Only actually delivered originals
are evidence. The supplied representation selects the requested incarnation;
the independent checker privately handles the exact local opening and spoilers.
For each note supply exact evidence_spans: start/end offsets WITHIN its delivered
original, matching text, and spatial_scope. understanding references supporting
notes and explains representative_basis and scope_limits. If no supported useful
understanding is available, return null with a focused material writer_gap at
/at_a_glance/text. Qualified visual observations use supplied images/applicabilities
only; without images return an empty list. With descriptive_reconsideration,
address concrete feedback using retained place evidence before focused new reads;
prior wording and decisions are not evidence."""

PLACE_CHECK_INSTRUCTION_V2 = """Independently check this exact place research against the delivered original
parents, qualified pixels when supplied, and complete private frame. Decide every
note's factual support, whole attached excerpt meaning, scope, incarnation and
local spoiler safety. Exact matching alone does not approve meaning. Do not
rewrite notes or silently replace rejected evidence. Safe narrower descriptive
spans may be identified as repair feedback while retaining rejected meanings.

Decide the understanding itself: does surviving approved support establish an
intelligible environmental character of the whole place, and does the dossier
provide useful material for describing it? A supported account of chronology,
territorial control, restoration progress or separate site locations is not
sufficient by itself. Inhabitants and traces of history may contribute through
what they make the place like. Do not credit private significance absent from
the proposed understanding. Local illustrations can cumulatively represent the
subject when their connection and scope are justified. Supported qualitative
interpretation needs no exact source adjective or universal source sentence.
No required mood, category, feature count or sensory detail; the absence of images
or sensory facts alone cannot make a useful understanding inadequate. Reject an
understanding that loses necessary support. Flag incidental mixed plot/status
material that fails the descriptive purpose as a research issue, without calling
true facts contradictions or weakening applicable safety qualifications.

Return descriptive_adequacy sufficient, limited or unusable and explain why.
Limited means an approved useful understanding with honest source limits, not
missing a preferred feature or second sentence. Unusable means there is no
approved useful understanding. Keep adequacy separate from literal correctness.
Return exact proposal_sha256/frame_sha256. Decide understanding only when present,
otherwise null. Cite actual delivered text witnesses and separately approved visual
observation IDs. Preserve source-owner gaps verbatim or omit unchanged ones; use
distinct keys for additional findings. Material gaps concern /at_a_glance/text."""


def _policy_instructions(policy: str) -> tuple[str, str]:
    if policy == PLACE_RESEARCH_POLICY:
        return PLACE_RESEARCH_INSTRUCTION, PLACE_CHECK_INSTRUCTION
    if policy == PLACE_RESEARCH_POLICY_V2:
        return PLACE_RESEARCH_INSTRUCTION_V2, PLACE_CHECK_INSTRUCTION_V2
    raise ValueError("Unknown place research policy")


def _generation_policy() -> dict[str, str]:
    return {"profile": "place_research", "sha256": digest(PLACE_RESEARCH_BASE_POLICY)}


def prepare_place_research_input(run: Any, basis: Any, *, seed_sha256: str,
        frame_sha256: str, policy: str = PLACE_RESEARCH_POLICY) -> dict[str, Any]:
    """Offer source identities/structure, never the earlier story proof packet."""
    from dataclasses import asdict

    from pipeline.research.guide_aag_research import _primary_structure

    _policy_instructions(policy)
    incarnation = {"representation": basis.brief.depiction.representation}
    if policy == PLACE_RESEARCH_POLICY:
        incarnation = {"label": basis.brief.depiction.label, **incarnation}
    docs = [{key: row[key] for key in ("document_id", "name", "url", "source_role") if key in row}
        for _, row in sorted(run.library.documents.items())
        if row.get("page_id") == basis.metadata.id and row.get("source_role") == "primary"]
    return {"schema_version": "place_research_input.v1", "generation_policy": _generation_policy(),
        "source_profile": "place", "descriptive_research_policy": policy,
        "subject": asdict(basis.metadata), "seed_sha256": seed_sha256,
        "descriptive_depiction_key": basis.inventory.depiction_key, "frame_sha256": frame_sha256,
        "incarnation": incarnation,
        "primary_documents": docs,
        "primary_structure": _primary_structure(run.library, docs, include_embedded_headings=True)}


def validate_place_proposal(proposal: PlaceResearchProposalV1, *, originals: Mapping[str, dict]) -> None:
    _gaps(proposal.writer_gaps)
    keys = {note.key for note in proposal.notes}
    if len(keys) != len(proposal.notes):
        raise ValueError("Duplicate place research note")
    if proposal.understanding is None:
        if not any(g.material for g in proposal.writer_gaps):
            raise ValueError("Missing place understanding requires an explicit material research gap")
    else:
        support = proposal.understanding.support_note_keys
        if len(support) != len(set(support)) or set(support) - keys:
            raise ValueError("Place understanding requires unique existing supporting notes")
    visual_ids = {v.id for v in proposal.visual_observations}
    if len(visual_ids) != len(proposal.visual_observations) or visual_ids & originals.keys():
        raise ValueError("Place visual observation identities collide or repeat")
    for note in proposal.notes:
        if set(note.visual_observation_ids) - visual_ids:
            raise ValueError("Place note cites unavailable visual observations")
        for span in note.evidence_spans:
            parent = originals.get(span.evidence_id)
            if parent is None or parent["text"][span.start:span.end] != span.text:
                raise ValueError("Place research span cites an undelivered or changed original")
    if any(set(g.evidence_ids) - originals.keys() for g in proposal.writer_gaps):
        raise ValueError("Place research gap cites undelivered originals")


def validate_place_assessment(assessment: PlaceResearchAssessmentV1, *, proposal: PlaceResearchProposalV1,
        frame_sha256: str, originals: Mapping[str, dict]) -> None:
    if not isinstance(assessment, PlaceResearchAssessmentV1):
        raise ValueError("Place research/check versions differ")
    if (assessment.proposal_sha256 != digest(proposal.model_dump(mode="json"))
            or assessment.frame_sha256 != frame_sha256):
        raise ValueError("Place check binds another proposal or safety frame")
    keys = [d.note_key for d in assessment.decisions]
    if len(keys) != len(set(keys)) or set(keys) != {n.key for n in proposal.notes}:
        raise ValueError("Place check must decide every exact note once")
    if (proposal.understanding is None) != (assessment.understanding_decision is None):
        raise ValueError("Place checker must decide the exact supplied understanding")
    notes = {n.key: n for n in proposal.notes}
    for decision in assessment.decisions:
        note = notes[decision.note_key]
        if not decision.evidence_ids and not decision.visual_observation_ids:
            raise ValueError("Place check decision requires original or visual witnesses")
        if set(decision.evidence_ids) - originals.keys():
            raise ValueError("Place check cites undelivered original proof")
        if set(decision.visual_observation_ids) - {v.id for v in proposal.visual_observations}:
            raise ValueError("Place check cites unavailable visual observations")
        if decision.decision == "approve" and (
                {s.evidence_id for s in note.evidence_spans} - set(decision.evidence_ids)
                or set(note.visual_observation_ids) - set(decision.visual_observation_ids)):
            raise ValueError("Place approval lacks every attached support witness")
    if assessment.understanding_decision == "approve":
        approved = {d.note_key for d in assessment.decisions if d.decision == "approve"}
        if set(proposal.understanding.support_note_keys) - approved:
            raise ValueError("Place understanding depends on rejected support")
    if assessment.descriptive_adequacy != "unusable" and assessment.understanding_decision != "approve":
        raise ValueError("Usable place research requires an approved supported understanding")
    _gaps(assessment.writer_gaps)
    if any(set(g.evidence_ids) - originals.keys() for g in assessment.writer_gaps):
        raise ValueError("Place check gap cites undelivered original proof")
    retained_place_gaps(proposal, assessment)


def retained_place_gaps(proposal: PlaceResearchProposalV1,
        assessment: PlaceResearchAssessmentV1) -> list[WriterGap]:
    merged = {g.key: g for g in proposal.writer_gaps}
    for gap in assessment.writer_gaps:
        if gap.key in merged and gap != merged[gap.key]:
            raise ValueError("Place check cannot rewrite a source-owner gap; omit it or use a distinct key")
        merged[gap.key] = gap
    if (assessment.understanding_decision != "approve" or assessment.descriptive_adequacy == "unusable"):
        if not any(g.material for g in merged.values()):
            key = "place-no-approved-understanding"
            if key in merged:
                raise ValueError("Place research gap uses a reserved missing-understanding key")
            merged[key] = WriterGap(key=key, field_path="/at_a_glance/text", material=True,
                explanation=assessment.adequacy_reason,
                evidence_ids=sorted({eid for d in assessment.decisions for eid in d.evidence_ids}))
    return list(merged.values())


def _accepted_understanding(proposal: PlaceResearchProposalV1, assessment: PlaceResearchAssessmentV1):
    return proposal.understanding if assessment.understanding_decision == "approve" else None


def validate_place_package(package: DescriptiveResearchPackageV4, *, library: Any) -> None:
    if (package.package_sha256 != digest(package.model_dump(mode="json", exclude={"package_sha256"}))
            or package.frame_sha256 != digest(package.frame)):
        raise ValueError("Place package or full safety frame changed")
    subject = package.frame.get("subject", {})
    if ((subject.get("id"), subject.get("kind"), subject.get("name")) != (
            package.page_id, package.page_kind, package.page_name)
            or not package.page_id.startswith(package.page_kind + "-")):
        raise ValueError("Place package identity differs from its safety frame")
    inp = package.research_input
    policy = inp.get("descriptive_research_policy")
    _policy_instructions(policy)
    if (inp.get("schema_version") != "place_research_input.v1"
            or inp.get("generation_policy") != _generation_policy() or inp.get("source_profile") != "place"
            or inp.get("subject") != subject or inp.get("frame_sha256") != package.frame_sha256
            or inp.get("seed_sha256") != package.seed_sha256
            or inp.get("descriptive_depiction_key") != package.depiction_key):
        raise ValueError("Place research input binds another subject, policy, seed or safety frame")
    forbidden = {"source_records", "checked_opening", "entry_situation", "constraints", "source_discovery_leads"}
    if forbidden & inp.keys():
        raise ValueError("Place research input contains private story/frame originals or inherited discovery")
    depiction = package.frame["checked_opening"]
    fields = ("label", "representation") if policy == PLACE_RESEARCH_POLICY else ("representation",)
    if inp.get("incarnation") != {k: depiction[k] for k in fields}:
        raise ValueError("Place research incarnation differs from the checked representation")
    records = packet_original_records(package.model_dump(mode="json"))
    validate_original_records(library, records)
    validate_place_proposal(package.proposal, originals=records)
    validate_place_assessment(package.assessment, proposal=package.proposal,
        frame_sha256=package.frame_sha256, originals=records)
    approved = {d.note_key for d in package.assessment.decisions if d.decision == "approve"}
    if (package.accepted_notes != [n for n in package.proposal.notes if n.key in approved]
            or package.accepted_understanding != _accepted_understanding(package.proposal, package.assessment)
            or package.limitations != package.proposal.limitations
            or package.writer_gaps != retained_place_gaps(package.proposal, package.assessment)
            or package.visual_observations != package.proposal.visual_observations):
        raise ValueError("Place package changed checked understanding, observations, limitations or gaps")
    if package.approved_lore_targets:
        raise ValueError("Place research cannot import accepted story link selections")
    if [o.role for o in package.origins] != ["source", "independent_check"]:
        raise ValueError("Place research requires both actual producers")
    validate_visual_observations(package.visual_observations, package.image_assets,
        package.image_applicabilities, frame_sha256=package.frame_sha256)
    if any(app.depiction_key != package.depiction_key for app in package.image_applicabilities):
        raise ValueError("Place image applies to another depiction")
    if package.image_assets:
        resolve_image_witnesses(package.image_applicabilities, package.image_assets,
            originals=records, store=getattr(library, "store", None))
    if package.visual_observations:
        validate_visual_bundle(package.visual_observations, package.image_assets, package.image_applicabilities,
            package.image_deliveries, frame_sha256=package.frame_sha256,
            store=getattr(library, "store", None), originals=records,
            producer_operations={o.role: (o.run_id, o.operation_id) for o in package.origins})


def research_place_package(run: Any, basis: Any, *, accepted_originals: Mapping[str, dict],
        seed_sha256: str, max_turns: int, phase_prefix: str = "place-research",
        check_max_turns: int | None = None, prior_package: Any = None,
        feedback: Sequence[str] = (), approved_lore_targets: Sequence[Any] = (),
        image_assets: Sequence[Any] = (), image_applicabilities: Sequence[Any] = ()) -> DescriptiveResearchPackageV4:
    """Use the ordinary source session; accepted originals belong to checking only."""
    check_max_turns = max_turns if check_max_turns is None else check_max_turns
    if any(type(n) is not int or n < 1 for n in (max_turns, check_max_turns)):
        raise ValueError("Place research and checking require positive bounded allowances")
    frame = _frame(basis)
    frame_sha256 = digest(frame)
    validate_original_records(run.library, accepted_originals)
    if referenced_evidence(frame) - accepted_originals.keys():
        raise ValueError("Place checker lacks authenticated opening/constraint originals")
    policy = getattr(run, "manifest", {}).get("frozen", {}).get("place_research_profile", PLACE_RESEARCH_POLICY)
    research_instruction, check_instruction = _policy_instructions(policy)
    packet = prepare_place_research_input(run, basis, seed_sha256=seed_sha256,
        frame_sha256=frame_sha256, policy=policy)
    attachments = {}
    if image_assets:
        if {a.id for a in image_assets} != {a.image_id for a in image_applicabilities}:
            raise ValueError("Every place image requires explicit qualified applicability")
        resolve_image_witnesses(image_applicabilities, image_assets,
            originals=accepted_originals, store=run.library.store)
        packet.update(image_assets=[a.model_dump(mode="json") for a in image_assets],
            image_applicabilities=[a.model_dump(mode="json") for a in image_applicabilities])
        attachments = {"image_attachments": image_attachments(image_assets, run.library.store)}
    prior_proof = {}
    if prior_package is not None:
        if not isinstance(prior_package, DescriptiveResearchPackageV4):
            raise ValueError("Place reconsideration requires a genuine place-research package")
        validate_place_package(prior_package, library=run.library)
        if (prior_package.frame != frame or prior_package.seed_sha256 != seed_sha256
                or prior_package.depiction_key != basis.inventory.depiction_key):
            raise ValueError("Place reconsideration requires the same subject, seed and frame")
        if not feedback or any(not isinstance(s, str) or not s.strip() for s in feedback):
            raise ValueError("Place reconsideration requires scoped independent feedback")
        if any(o.run_id == run.run_id and o.artifact_path.endswith("/" + phase_prefix + suffix + ".json")
                for o in prior_package.origins for suffix in ("", "-check")):
            raise ValueError("Place reconsideration requires fresh named phases")
        previous = packet_original_records(prior_package.model_dump(mode="json"))
        ids = referenced_evidence(prior_package.proposal)
        prior_proof = {eid: previous[eid] for eid in sorted(ids)}
        packet["descriptive_reconsideration"] = {"previous_package_sha256": prior_package.package_sha256,
            "previous_proposal": prior_package.proposal.model_dump(mode="json"),
            "previous_assessment": prior_package.assessment.model_dump(mode="json"), "feedback": list(feedback)}
        # Previously delivered place observations are reusable. The old private
        # safety dossier is never merged into this research conversation.
        packet["place_research_originals"] = list(prior_proof.values())
    elif feedback:
        raise ValueError("Initial place research cannot inherit correction feedback")

    # `research_input` describes immutable bootstrap metadata. Reconsideration
    # proof is delivered through the standard original container only afterwards.
    research_input = dict(packet)
    research_input.pop("place_research_originals", None)
    if prior_proof:
        packet.pop("place_research_originals")
        packet["source_records"] = list(prior_proof.values())

    def validate_source(value, ids):
        validate_place_proposal(value, originals={eid: run.library.record(eid) for eid in ids})
        validate_visual_observations(value.visual_observations, image_assets, image_applicabilities,
            frame_sha256=frame_sha256)

    source = run.phase(basis.metadata.id, phase_prefix, basis.metadata.id + "-research",
        PlaceResearchProposalV1, research_instruction, packet,
        terminal="submit_place_research", max_turns=max_turns, source_tools=True,
        policy_profile="place_research", source_profile="place", semantic_validator=validate_source, **attachments)
    proposal = PlaceResearchProposalV1.model_validate_json(source.payload.model_dump_json())
    source_originals = phase_original_records(source)
    validate_original_records(run.library, source_originals)
    validate_place_proposal(proposal, originals=source_originals)
    all_originals = merge_original_records(accepted_originals, source_originals)
    required = referenced_evidence(frame, proposal)
    required |= {eid for app in image_applicabilities for eid in [*app.location_evidence_ids,
        *app.depiction_evidence_ids, *app.opening_evidence_ids]}
    if required - all_originals.keys():
        raise ValueError("Place checker lacks actually delivered necessary proof")
    check_packet = {"generation_policy": _generation_policy(), "descriptive_research_policy": policy,
        "seed_sha256": seed_sha256, "frame_sha256": frame_sha256,
        "descriptive_depiction_key": basis.inventory.depiction_key, "subject": frame["subject"],
        "frame": frame, "research_input_sha256": digest(research_input),
        "proposal": proposal.model_dump(mode="json"), "proposal_sha256": digest(proposal.model_dump(mode="json")),
        "source_records": [all_originals[eid] for eid in sorted(required)]}
    if image_assets:
        check_packet.update(image_assets=packet["image_assets"], image_applicabilities=packet["image_applicabilities"],
            image_witnesses=resolve_image_witnesses(image_applicabilities, image_assets,
                originals=all_originals, store=run.library.store))
    check = run.phase(basis.metadata.id, phase_prefix + "-check", basis.metadata.id + "-boundary",
        PlaceResearchAssessmentV1, check_instruction, check_packet,
        terminal="submit_place_research_check", max_turns=check_max_turns, source_tools=False,
        policy_profile="place_research", semantic_validator=lambda value, ids: validate_place_assessment(value,
            proposal=proposal, frame_sha256=frame_sha256,
            originals={eid: run.library.record(eid) for eid in ids}), **attachments)
    assessment = PlaceResearchAssessmentV1.model_validate_json(check.payload.model_dump_json())
    check_originals = phase_original_records(check)
    if packet_original_records(check_packet) != check_originals:
        raise ValueError("Place checker original delivery differs from its exact packet")
    validate_place_assessment(assessment, proposal=proposal, frame_sha256=frame_sha256, originals=check_originals)
    approved = {d.note_key for d in assessment.decisions if d.decision == "approve"}
    records = merge_original_records(all_originals, check_originals)
    value = dict(page_id=basis.metadata.id, page_kind=basis.metadata.kind, page_name=basis.metadata.name,
        depiction_key=basis.inventory.depiction_key, seed_sha256=seed_sha256, frame=frame, frame_sha256=frame_sha256,
        proposal=proposal, assessment=assessment, accepted_notes=[n for n in proposal.notes if n.key in approved],
        research_input=research_input, accepted_understanding=_accepted_understanding(proposal, assessment),
        limitations=proposal.limitations, writer_gaps=retained_place_gaps(proposal, assessment),
        source_records=[records[eid] for eid in sorted(records)], approved_lore_targets=[],
        origins=[phase_origin(source, role="source", packet=packet, run_id=run.run_id),
            phase_origin(check, role="independent_check", packet=check_packet, run_id=run.run_id)],
        visual_observations=proposal.visual_observations, image_assets=list(image_assets),
        image_applicabilities=list(image_applicabilities),
        image_deliveries=([image_delivery_from_operation(run.directory, p.operation_id) for p in (source, check)]
            if image_assets else []))
    unsigned = DescriptiveResearchPackageV4(**value, package_sha256="0" * 64)
    package = unsigned.model_copy(update={"package_sha256": digest(unsigned.model_dump(mode="json", exclude={"package_sha256"}))})
    validate_place_package(package, library=run.library)
    return package


def authenticate_place_package(package: DescriptiveResearchPackageV4, *, library: Any, root: Any) -> None:
    from pipeline.research.guide_correction_inputs import _completed_phase
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        verify_native_producer,
    )

    validate_place_package(package, library=library)
    for origin, model, terminal, result in zip(package.origins,
            (PlaceResearchProposalV1, PlaceResearchAssessmentV1),
            ("submit_place_research", "submit_place_research_check"),
            (package.proposal, package.assessment), strict=True):
        if origin.run_id != root.manifest["frozen"]["run_id"]:
            raise ValueError("Place research producer belongs to another run")
        root.read(origin.artifact_path, manifested=True)
        phase = _completed_phase(root, origin.artifact_path)
        verify_native_producer(root, phase)
        action, _ = authenticated_native_action(root, origin.operation_id, phase.artifact["history"])
        header, packet = phase.artifact["header"], phase.packet
        if (header["schema_version"] != model.__name__ + ".v1" or header["subject_id"] != package.page_id
                or header["model_operation_id"] != origin.operation_id
                or header.get("input_hashes", {}).get("packet") != origin.phase_input_sha256
                or action.get("name") != terminal or action.get("arguments") != result.model_dump(mode="json")
                or phase.artifact["payload"] != result.model_dump(mode="json")):
            raise ValueError("Place package differs from its actual native producer")
        if (packet.get("seed_sha256") != package.seed_sha256 or packet.get("frame_sha256") != package.frame_sha256
                or packet.get("descriptive_depiction_key") != package.depiction_key
                or packet.get("descriptive_research_policy") != package.research_input["descriptive_research_policy"]
                or packet.get("generation_policy") != _generation_policy()):
            raise ValueError("Place producer binds another frame, depiction, seed or policy")
        if origin.role == "source":
            actual_input = {k: v for k, v in packet.items() if k != "source_records"}
            if actual_input != package.research_input:
                raise ValueError("Place source producer used another compact research input")
            source_records = phase_original_records(phase)
            validate_place_proposal(package.proposal, originals=source_records)
            if "source_records" in packet:
                prior = packet.get("descriptive_reconsideration")
                if not isinstance(prior, dict):
                    raise ValueError("Initial place research received unqualified inherited originals")
                allowed = referenced_evidence(prior["previous_proposal"])
                if set(packet_original_records(packet)) - allowed:
                    raise ValueError("Place reconsideration imported unrelated private proof")
        else:
            if (packet.get("frame") != package.frame
                    or packet.get("proposal") != package.proposal.model_dump(mode="json")
                    or packet.get("proposal_sha256") != digest(package.proposal.model_dump(mode="json"))
                    or packet.get("research_input_sha256") != digest(package.research_input)):
                raise ValueError("Place checker received another proposal, input or full safety frame")
            required = referenced_evidence(package.frame, package.proposal)
            if required - phase_original_records(phase).keys():
                raise ValueError("Place checker lacks its original safety and descriptive witnesses")
        if phase_origin(phase, role=origin.role, packet=packet, run_id=origin.run_id) != origin:
            raise ValueError("Place producer original delivery or operation binding changed")
    if package.visual_observations:
        validate_visual_bundle(package.visual_observations, package.image_assets, package.image_applicabilities,
            package.image_deliveries, frame_sha256=package.frame_sha256, store=library.store,
            originals=packet_original_records(package.model_dump(mode="json")),
            run_roots={o.run_id: root.physical_path for o in package.origins},
            producer_operations={o.role: (o.run_id, o.operation_id) for o in package.origins})
