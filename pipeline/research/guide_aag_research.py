"""Dedicated descriptive research, with a checked private evidence package."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from pipeline.research.guide_aag_contracts import (
    AagObservationAssessmentV2,
    AagObservationAssessmentV3,
    AagObservationProposalV2,
    AagObservationProposalV3,
    DescriptiveResearchPackageV2,
    DescriptiveResearchPackageV3,
    aag_accepted_orientation,
    aag_effective_selection,
    phase_origin,
    retained_aag_gaps,
    validate_aag_assessment,
    validate_aag_package,
    validate_aag_proposal,
)
from pipeline.research.guide_authoring import ApprovedLoreTarget
from pipeline.research.guide_delivery import (
    merge_original_records,
    packet_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_descriptive import _frame, _source_packet
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest
from pipeline.research.visual_evidence import (
    ImageApplicabilityV1,
    ImageAssetV1,
    image_attachments,
    image_delivery_from_operation,
    resolve_image_witnesses,
    validate_visual_bundle,
    validate_visual_observations,
)

AAG_RESEARCH_POLICY = "aag_descriptive_research.v2"
AAG_RESEARCH_POLICY_V3 = "aag_descriptive_research.v3"
AAG_RESEARCH_INSTRUCTION = """Research what this place looks and feels like for
a short in-world description. Do not draft the description. Establish its
essential identity and representative physical or experiential qualities.
Select qualities that together create a coherent picture of the whole place;
borders and a collection of individual sites are not a substitute for that
picture. Supported interpretive impressions can help connect descriptive facts;
their exact adjective need not appear in a source, and none is required.
Inspect descriptive passages and follow focused source leads when useful;
the first paragraph or first named landmark need not describe the whole place.
The primary structure and source handles are discovery leads, not evidence.

Return neutral notes: identity, description, or a supported interpretive
impression. These are optional ingredients, not a required list or a finished
caption. No mood, sensory category, feature count or narrative theme is required.
Describe a static picture, without historical explanations, current-event
briefings, former-versus-present comparisons or summaries of the local plot.
An essential resident may identify whose home/lair this is; no biography is needed.

Ground each note in exact evidence_spans from originals actually delivered.
start/end are character offsets WITHIN that evidence record's text; text must
equal that exact span. Choose descriptive spans without unnecessary surrounding
plot prose. Respect spatial/speaker/version qualifications in the private
checked frame and retain an appropriate concise spatial_scope. Do not generalize a
single room or camp into the whole place. Supported qualitative atmosphere may
be inferred from circumstances; literal sounds, smells, weather or magic require
original support. Never treat game availability as fictional perception.

The complete checked frame is private safety context, not material the writer
must mention. Respect the actual incarnation, local opening and protected facts.
Use focused existing source tools; do not launch another regional investigation.
Return a focused material writer_gap at /at_a_glance/text if essential description
is unavailable. Use no pilot answer list and copy no earlier caption.
When descriptive_reconsideration is supplied, reconsider the exact prior notes
against the independent decisions and scoped feedback. Existing originals remain
evidence; do not rediscover unchanged material needlessly. Revise, remove or add
neutral notes as needed, and use focused tools for genuinely missing support.
The prior decisions are context for this fresh proposal, not text to copy and
not authority to override originals or the checked frame.
"""

AAG_RESEARCH_CHECK_INSTRUCTION = """Independently check these exact descriptive
notes against the supplied originals and private frame. Decide every note_key
once; do not rewrite notes or add facts. Verify each literal span and its actual
subject, spatial/version/speaker qualification and local spoiler safety.
Interpretive atmosphere may follow from grounded circumstances without the
source using the same adjective; it cannot establish unsupported literal sights,
sounds, smells, weather or magical effects. Check that the notes offer a useful
representative overall impression, not a collection of true minor-site details
or event updates. Cumulative representative support is valid; no single universal
passage, preferred mood or feature count is required. Neutral notes must not
prewrite a caption or import an old/new comparison into the writer's brief.
Approve or reject exact supplied notes; identify essential missing descriptive
support as material writer_gaps at /at_a_glance/text. Do not invent missing facts.
Return the exact proposal_sha256 and frame_sha256 supplied here.
"""

AAG_RESEARCH_INSTRUCTION_V3 = """Prepare compact descriptive material for a vivid one- or two-sentence
in-world description of the supplied place. Choose material that helps a newcomer
picture what the place is like. Do not write the caption.
Inspect relevant primary descriptive and overview passages in context before choosing cropped fragments.

Select material that offers a useful picture together. Terrain,
architecture, ordinary life, inhabitants and major internal features are
possible ingredients, not required categories. A place can have contrasting
qualities; do not force them into one mood or a story about change. Omit
updates, historical explanations and separate sights that do not help the
description. Do not add facts just to give the writer a second sentence.

Supply exact, self-contained descriptive passages with evidence IDs and
necessary subject, local, conditional or speaker qualifications. Notes may
clarify identity or relationships but are not an exhaustive list of usable
meanings. Suggest a connection only when useful; prescribe no theme,
sentence plan or wording. Select the writing material explicitly; retain
unselected candidates privately.

Check version, local opening and spoiler safety privately. Do not grant a
whole article or mixed plot paragraph because part is useful. Do not make
local evidence regionwide. Reuse suitable delivered material before making
focused reads for a concrete gap. Use qualified visual evidence only through
the checked image path, with observations distinguished from quotations.

If the evidence is safe but limited, retain it and state that limitation
privately so a draft can be seen. Report an unusable basis only when no
honest relevant caption can be supported or necessary applicability and
scope cannot be established. Missing a preferred mood or feature is not
an unusable basis.

Return candidate notes and selected_note_keys in the intended delivery order.
Each selected key selects every attached passage/visual observation of that note.
Use exact evidence_spans with start/end character offsets WITHIN an actually
delivered original and literal matching text. Keep enough contiguous context
to identify its subject; do not stitch separate fragments into one quotation.
Use spatial_scope for necessary concise claim limits. Optional orientation
contains text and note_keys from the selected set, never a drafted caption.
Use null when no orientation helps. Visual observations must reference supplied
qualified image assets and applicability hashes; never invent text offsets for
pixels. Without supplied images, return visual_observations=[] and no visual IDs.
Safe literary thinness is a nonmaterial writer_gap; actual missing support,
applicability or safety is material. Gaps belong to /at_a_glance/text.
When descriptive_reconsideration is supplied, address its concrete feedback
using retained originals before focused new reads. Preserve useful support;
prior captions/decisions are not source evidence or authority to override it.
"""

AAG_RESEARCH_CHECK_INSTRUCTION_V3 = """Independently check the supplied candidate
notes, selected_note_keys, optional orientation and original proof against the
private frame. Decide every exact note_key once; do not rewrite or add material.
Approval authorizes the full descriptive meaning of ALL attached writing
passages, not only the note's compressed paraphrase. Check literal spans and
self-contained subject, incarnation, spatial, conditional and speaker context,
and local spoiler safety. A matching crop is not by itself proof of safe meaning.
Supported interpretation need not repeat an original adjective; concrete sights,
sounds, smells, actions, weather or magical effects require actual support.
For visual notes inspect the attached pixels yourself, verify qualified scene
applicability, and list every approved visual_observation_id in that decision.
No images or filenames-as-prose may masquerade as exact text originals.

Decide orientation approve/reject exactly when supplied, otherwise null. It must
be supported by its selected referenced notes and prescribe no caption wording.
The host safely excludes rejected selected notes; it never adds unselected ones.
Assess the surviving safe selection: a limited but honest relevant basis remains
draftable. Missing preferred vividness, theme, mood, ingredient count or second
feature is nonmaterial, not a pre-draft veto. A genuinely missing qualification,
unresolved applicability, unsafe revelation or no honest basis is material.
Report focused gaps at /at_a_glance/text; do not invent missing facts.
The host retains proposal writer_gaps verbatim. Omit unchanged
owner gaps from your return, or repeat their exact complete objects. Use a
distinct key for an additional independent finding; do not paraphrase, replace
or change the material flag of an existing source-owner gap.
Keep source/safety judgments separate from literary quality. Return the supplied
proposal_sha256 and frame_sha256 exactly. Cite delivered original evidence IDs;
visual_observation_ids are a separate typed witness list, not text evidence IDs.
"""


_EMBEDDED_HEADING = re.compile(
    r"(?m)^[ \t]*(?P<heading>(?P<marks>={1,6})[^=\r\n]{1,160}(?P=marks))[ \t]*\r?$"
)


def _primary_structure(library: Any, documents: Sequence[dict[str, Any]], *,
        include_embedded_headings: bool = False) -> list[dict[str, Any]]:
    """Offer bounded structural leads, not extra undelivered source claims."""
    result = []
    for document in documents:
        units = getattr(library, "_units", {}).get(document["document_id"], [])
        headings = []
        scan_remaining, leads_remaining = 65536, 32
        for unit in units:
            item = {k: unit[k] for k in ("block_id", "block_index", "headings", "heading_ids", "kind") if k in unit}
            if (include_embedded_headings and len(headings) < 256 and scan_remaining and leads_remaining
                    and unit.get("kind") in {"paragraph", "list_item"}
                    and ("block_id" in unit or "block_index" in unit)):
                text = unit.get("text", "")
                scanned = text[:min(32768, scan_remaining)]
                scan_remaining -= len(scanned)
                if len(scanned) < len(text):
                    # A scan boundary cannot turn half of a source line into a
                    # seemingly complete heading. Offsets remain block-local.
                    scanned = scanned[:scanned.rfind("\n") + 1]
                leads = []
                for match in _EMBEDDED_HEADING.finditer(scanned):
                    literal = match.group("heading")
                    if not literal.strip("= \t"):
                        continue
                    leads.append({"text": literal, "start": match.start("heading"),
                        "end": match.end("heading"), "offset_basis": "normalized_block_text",
                        "status": "discovery_lead_only_not_evidence"})
                    leads_remaining -= 1
                    if not leads_remaining:
                        break
                if leads:
                    item["embedded_heading_leads"] = leads
            if item and item not in headings:
                headings.append(item)
        result.append({"document_id": document["document_id"], "structure": headings[:256],
            "truncated": len(headings) > 256})
    return result


def research_aag_package(run: Any, basis: Any, *, accepted_originals: Mapping[str, dict[str, Any]],
        seed_sha256: str, max_turns: int, phase_prefix: str = "guide-aag-research",
        check_max_turns: int | None = None,
        prior_package: DescriptiveResearchPackageV2 | None = None,
        feedback: Sequence[str] = (),
        approved_lore_targets: Sequence[ApprovedLoreTarget] = (),
        semantic_version: int | None = None,
        image_assets: Sequence[ImageAssetV1] = (),
        image_applicabilities: Sequence[ImageApplicabilityV1] = ()) -> DescriptiveResearchPackageV2:
    if semantic_version == 4:
        from pipeline.research.place_research import research_place_package

        return research_place_package(run, basis, accepted_originals=accepted_originals,
            seed_sha256=seed_sha256, max_turns=max_turns, phase_prefix=phase_prefix,
            check_max_turns=check_max_turns, prior_package=prior_package, feedback=feedback,
            approved_lore_targets=approved_lore_targets, image_assets=image_assets,
            image_applicabilities=image_applicabilities)
    if semantic_version is None:
        semantic_version = (3 if getattr(run, "manifest", {}).get("frozen", {}).get(
            "aag_stage_profile") == "descriptive_aag_stage.v2" else 2)
    if semantic_version not in {2, 3}:
        raise ValueError("Unknown AAG research semantic version")
    if semantic_version == 2 and (image_assets or image_applicabilities):
        raise ValueError("Historical AAG research cannot acquire image semantics")
    proposal_model = AagObservationProposalV3 if semantic_version == 3 else AagObservationProposalV2
    assessment_model = AagObservationAssessmentV3 if semantic_version == 3 else AagObservationAssessmentV2
    package_model = DescriptiveResearchPackageV3 if semantic_version == 3 else DescriptiveResearchPackageV2
    research_policy = AAG_RESEARCH_POLICY_V3 if semantic_version == 3 else AAG_RESEARCH_POLICY
    if type(max_turns) is not int or max_turns < 1:
        raise ValueError("AAG descriptive research requires a positive bounded allowance")
    check_max_turns = max_turns if check_max_turns is None else check_max_turns
    if type(check_max_turns) is not int or check_max_turns < 1:
        raise ValueError("AAG descriptive check requires a positive bounded allowance")
    frame = _frame(basis)
    packet = _source_packet(run, basis, accepted_originals, frame)
    packet.update(descriptive_research_policy=research_policy, seed_sha256=seed_sha256,
        descriptive_depiction_key=basis.inventory.depiction_key,
        primary_structure=_primary_structure(run.library, packet["primary_documents"],
            include_embedded_headings=semantic_version == 3))
    attachments = {}
    if image_assets:
        if {a.image_id for a in image_applicabilities} != {a.id for a in image_assets}:
            raise ValueError("AAG images require explicit applicability for every asset")
        image_originals = {eid for app in image_applicabilities for eid in [*app.location_evidence_ids,
            *app.depiction_evidence_ids, *app.opening_evidence_ids]}
        witnesses = resolve_image_witnesses(image_applicabilities, image_assets,
            originals=accepted_originals, store=run.library.store)
        combined = merge_original_records(packet_original_records(packet),
            {eid: accepted_originals[eid] for eid in sorted(image_originals & accepted_originals.keys())})
        packet["source_records"] = [combined[eid] for eid in sorted(combined)]
        packet.pop("source_selection", None)
        packet.update(image_assets=[a.model_dump(mode="json") for a in image_assets],
            image_applicabilities=[a.model_dump(mode="json") for a in image_applicabilities],
            image_witnesses=witnesses)
        attachments = {"image_attachments": image_attachments(image_assets, run.library.store)}
    reconsideration = None
    prior_proof = {}
    if prior_package is not None:
        validate_aag_package(prior_package, library=run.library)
        if (prior_package.page_id != basis.metadata.id or prior_package.seed_sha256 != seed_sha256
                or prior_package.depiction_key != basis.inventory.depiction_key or prior_package.frame != frame):
            raise ValueError("AAG reconsideration requires the same exact place, seed and checked frame")
        if not feedback or any(not isinstance(item, str) or not item.strip() for item in feedback):
            raise ValueError("AAG reconsideration requires scoped independent feedback")
        # A new attempt must not collide with or overwrite either prior native
        # operation. The normal phase runner independently enforces immutable
        # exact-input replay for the chosen new names.
        if any(origin.artifact_path.endswith("/" + phase_prefix + suffix + ".json")
                for origin in prior_package.origins for suffix in ("", "-check")):
            raise ValueError("AAG reconsideration requires new named source/check phases")
        prior_records = packet_original_records(prior_package.model_dump(mode="json"))
        ids = referenced_evidence(prior_package.proposal, prior_package.assessment, prior_package.writer_gaps)
        if ids - prior_records.keys():
            raise ValueError("AAG reconsideration lacks its previously delivered original proof")
        prior_proof = {eid: prior_records[eid] for eid in sorted(ids)}
        reconsideration = {"previous_package_sha256": prior_package.package_sha256,
            "previous_proposal": prior_package.proposal.model_dump(mode="json"),
            "previous_assessment": prior_package.assessment.model_dump(mode="json"),
            "previous_writer_gaps": [g.model_dump(mode="json") for g in prior_package.writer_gaps],
            "previous_origins": [o.model_dump(mode="json") for o in prior_package.origins],
            "feedback": list(feedback)}
        combined = merge_original_records(packet_original_records(packet), prior_proof)
        packet["source_records"] = [combined[eid] for eid in sorted(combined)]
        packet["descriptive_reconsideration"] = reconsideration
        # That helper summary describes the earlier bounded selection, not this
        # augmented delivery. Keep the actual records authoritative rather than
        # advertising stale omitted-ID or serialized-size diagnostics.
        packet.pop("source_selection", None)
    elif feedback:
        raise ValueError("Initial AAG research cannot inherit reconsideration feedback")
    def validate_source(proposal: Any, ids: set[str]) -> None:
        validate_aag_proposal(proposal, originals={eid: run.library.record(eid) for eid in ids})
        if semantic_version == 3:
            validate_visual_observations(proposal.visual_observations, image_assets,
                image_applicabilities, frame_sha256=digest(frame))

    source = run.phase(basis.metadata.id, phase_prefix, basis.metadata.id + "-research",
        proposal_model, AAG_RESEARCH_INSTRUCTION_V3 if semantic_version == 3 else AAG_RESEARCH_INSTRUCTION, packet,
        terminal="submit_aag_descriptive_notes", max_turns=max_turns, source_tools=True,
        policy_profile="caption", semantic_validator=validate_source, **attachments)
    proposal = proposal_model.model_validate_json(source.payload.model_dump_json())
    if semantic_version == 3:
        validate_visual_observations(proposal.visual_observations, image_assets,
            image_applicabilities, frame_sha256=digest(frame))
    source_originals = phase_original_records(source)
    validate_original_records(run.library, source_originals)
    validate_aag_proposal(proposal, originals=source_originals)
    initial = packet_original_records(packet)
    if initial.keys() - source_originals.keys():
        raise ValueError("AAG research did not receive its actual starting originals")
    merge_original_records(initial, source_originals)
    required = referenced_evidence(frame, proposal) | set(prior_proof)
    if semantic_version == 3:
        required |= {eid for app in image_applicabilities for eid in [*app.location_evidence_ids,
            *app.depiction_evidence_ids, *app.opening_evidence_ids] if eid in source_originals}
    if required - source_originals.keys():
        raise ValueError("AAG descriptive check needs actually delivered original proof")
    check_packet = {**frame, "descriptive_research_policy": research_policy,
        "descriptive_depiction_key": basis.inventory.depiction_key,
        "seed_sha256": seed_sha256, "frame_sha256": digest(frame),
        "proposal": proposal.model_dump(mode="json"),
        "proposal_sha256": digest(proposal.model_dump(mode="json")),
        **select_guide_sources(run.library, offered_evidence_ids=required, required_evidence_ids=required,
            max_chars=int(getattr(run.config, "editorial_input_target", 40000)))}
    if image_assets:
        check_packet.update(image_assets=packet["image_assets"], image_applicabilities=packet["image_applicabilities"],
            image_witnesses=packet["image_witnesses"])
    if reconsideration is not None:
        check_packet["descriptive_reconsideration"] = reconsideration
    check = run.phase(basis.metadata.id, phase_prefix + "-check", basis.metadata.id + "-boundary",
        assessment_model, AAG_RESEARCH_CHECK_INSTRUCTION_V3 if semantic_version == 3 else AAG_RESEARCH_CHECK_INSTRUCTION, check_packet,
        terminal="submit_aag_descriptive_check", max_turns=check_max_turns, source_tools=False,
        policy_profile="caption", semantic_validator=lambda a, ids: validate_aag_assessment(a,
            proposal=proposal, frame_sha256=digest(frame),
            originals={eid: run.library.record(eid) for eid in ids}), **attachments)
    assessment = assessment_model.model_validate_json(check.payload.model_dump_json())
    check_originals = phase_original_records(check)
    validate_original_records(run.library, check_originals)
    validate_aag_assessment(assessment, proposal=proposal, frame_sha256=digest(frame), originals=check_originals)
    if packet_original_records(check_packet) != check_originals:
        raise ValueError("AAG independent check original delivery changed")
    accepted = {d.note_key for d in assessment.decisions if d.decision == "approve"}
    gaps = retained_aag_gaps(proposal, assessment)
    originals = merge_original_records(accepted_originals, source_originals, check_originals)
    value = dict(schema_version="descriptive_research_package.v3" if semantic_version == 3 else "descriptive_research_package.v2", page_id=basis.metadata.id,
        page_kind=basis.metadata.kind, page_name=basis.metadata.name,
        depiction_key=basis.inventory.depiction_key, seed_sha256=seed_sha256,
        frame=frame, frame_sha256=digest(frame), proposal=proposal.model_dump(mode="json"),
        assessment=assessment.model_dump(mode="json"),
        accepted_notes=[n.model_dump(mode="json") for n in proposal.notes if n.key in accepted],
        writer_gaps=[g.model_dump(mode="json") for g in gaps],
        source_records=[originals[eid] for eid in sorted(originals)],
        approved_lore_targets=[t.model_dump(mode="json") for t in approved_lore_targets],
        origins=[phase_origin(source, role="source", packet=packet, run_id=run.run_id).model_dump(mode="json"),
            phase_origin(check, role="independent_check", packet=check_packet, run_id=run.run_id).model_dump(mode="json")])
    if semantic_version == 3:
        selected, excluded = aag_effective_selection(proposal, assessment)
        orientation = aag_accepted_orientation(proposal, assessment)
        value.update(selected_note_keys=selected, excluded_selected_keys=excluded,
            accepted_orientation=orientation.model_dump(mode="json") if orientation else None,
            visual_observations=[v.model_dump(mode="json") for v in proposal.visual_observations],
            image_assets=[a.model_dump(mode="json") for a in image_assets],
            image_applicabilities=[a.model_dump(mode="json") for a in image_applicabilities],
            image_deliveries=([image_delivery_from_operation(run.directory, p.operation_id).model_dump(mode="json")
                for p in (source, check)] if image_assets else []))
    package = package_model.model_validate_json(__import__("json").dumps(
        {**value, "package_sha256": digest(value)}))
    validate_aag_package(package, library=run.library)
    return package


def authenticate_aag_package(package: DescriptiveResearchPackageV2, *, library: Any, root: Any) -> None:
    """Authenticate the real source/check submissions before importing a brief."""
    from pipeline.research.guide_aag_contracts import DescriptiveResearchPackageV4

    if isinstance(package, DescriptiveResearchPackageV4):
        from pipeline.research.place_research import authenticate_place_package

        authenticate_place_package(package, library=library, root=root)
        return
    from pipeline.research.guide_correction_inputs import _completed_phase
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        verify_native_producer,
    )

    validate_aag_package(package, library=library)
    v3 = isinstance(package, DescriptiveResearchPackageV3)
    expected = [("source", "AagObservationProposalV3.v1" if v3 else "AagObservationProposalV2.v1", "submit_aag_descriptive_notes", package.proposal),
        ("independent_check", "AagObservationAssessmentV3.v1" if v3 else "AagObservationAssessmentV2.v1", "submit_aag_descriptive_check", package.assessment)]
    for origin, (role, schema, terminal, result) in zip(package.origins, expected, strict=True):
        if origin.run_id != root.manifest["frozen"]["run_id"]:
            raise ValueError("AAG research origin belongs to another producing run")
        root.read(origin.artifact_path, manifested=True)
        phase = _completed_phase(root, origin.artifact_path)
        verify_native_producer(root, phase)
        header = phase.artifact["header"]
        action, _ = authenticated_native_action(root, origin.operation_id, phase.artifact["history"])
        if (header["schema_version"] != schema or header["subject_id"] != package.page_id
                or header["model_operation_id"] != origin.operation_id or action.get("name") != terminal
                or phase.artifact["payload"] != result.model_dump(mode="json")
                or action.get("arguments") != result.model_dump(mode="json")
                or header.get("input_hashes", {}).get("packet") != origin.phase_input_sha256):
            raise ValueError("AAG research package differs from its actual native producers")
        packet = phase.packet
        if (packet.get("seed_sha256") != package.seed_sha256
                or packet.get("descriptive_research_policy") != (AAG_RESEARCH_POLICY_V3 if v3 else AAG_RESEARCH_POLICY)
                or packet.get("descriptive_depiction_key") != package.depiction_key
                or any(packet.get(k) != v for k, v in package.frame.items())
                or origin.output_sha256 != digest(result.model_dump(mode="json"))):
            raise ValueError("AAG research producer used another frame, seed or policy")
        if role == "independent_check" and (packet.get("proposal") != package.proposal.model_dump(mode="json")
                or packet.get("proposal_sha256") != digest(package.proposal.model_dump(mode="json"))
                or packet.get("frame_sha256") != package.frame_sha256):
            raise ValueError("AAG independent checker received another proposal or frame binding")
        actual = phase_origin(phase, role=role,
            packet={k: v for k, v in packet.items() if k != "source_discovery_leads"}, run_id=origin.run_id)
        if actual != origin:
            raise ValueError("AAG research package changed original delivery or producer history")
        if v3 and (packet.get("image_assets", []) != [a.model_dump(mode="json") for a in package.image_assets]
                or packet.get("image_applicabilities", []) != [a.model_dump(mode="json") for a in package.image_applicabilities]):
            raise ValueError("AAG image qualification differs from its actual producer input")
        if v3 and package.image_assets and packet.get("image_witnesses") != resolve_image_witnesses(
                package.image_applicabilities, package.image_assets,
                originals=packet_original_records(package.model_dump(mode="json")), store=library.store):
            raise ValueError("AAG image qualification witnesses differ from actual producer input")
    if v3 and package.visual_observations:
        validate_visual_bundle(package.visual_observations, package.image_assets,
            package.image_applicabilities, package.image_deliveries, frame_sha256=package.frame_sha256,
            store=library.store, originals=packet_original_records(package.model_dump(mode="json")),
            run_roots={o.run_id: root.physical_path for o in package.origins},
            producer_operations={o.role: (o.run_id, o.operation_id) for o in package.origins})


def research_package_correction_used(package: DescriptiveResearchPackageV2, *, library: Any, root: Any) -> bool:
    """Read correction lineage from the authenticated source operation, never a caller flag."""
    from pipeline.research.guide_correction_inputs import _completed_phase

    authenticate_aag_package(package, library=library, root=root)
    phase = _completed_phase(root, package.origins[0].artifact_path)
    return phase.packet.get("descriptive_reconsideration") is not None
