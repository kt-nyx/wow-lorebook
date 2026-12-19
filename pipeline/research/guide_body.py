"""Independent body authoring and explicit caption/body composition.

The public guide models stay unchanged. This private response cannot write the
caption; the host combines two genuinely different producers before binding a
whole manuscript. Neither a component nor its composition approves publication.
"""
from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, create_model

from pipeline.contracts.guide_v2 import (
    ID,
    SHA256,
    GuideModel,
    InstanceGuideV2,
    RichText,
    ZoneGuideV2,
)
from pipeline.contracts.models import SourcePointer
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    AuthorDraftPayload,
    AuthorFieldEvidence,
    GuideSelection,
    LoreLinkOccurrence,
    PreparedGuidePlan,
    WriterGap,
    _character_spec,
    _evidence,
    _landmark_spec,
    _lore_label_key,
    _same_selected_structure,
    _source_snapshot,
    _story_spec,
    _target_labels,
    bind_author_prose,
    planned_field_evidence_paths,
    summary_field_assignment,
    writer_packet_projection,
)
from pipeline.research.guide_caption import (
    CAPTION_FIELD,
    validate_caption_reuse,
)
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_delivery import (
    merge_original_records,
    original_delivery_receipt,
    packet_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_editorial_policy import (
    CHAPTER_TITLE_POLICY,
    CHARACTER_PORTRAIT_POLICY,
    HISTORY_CLARITY_POLICY,
    HISTORY_SECTION_POLICY,
    IN_WORLD_VOICE_POLICY,
    PLOT_SPOILER_POLICY,
    STORY_INVITATION_POLICY,
)
from pipeline.research.models import EditorialModel, Text
from pipeline.research.runtime import digest


def _body_model(name: str, public: type[GuideModel]) -> type[BaseModel]:
    # Reuse field constraints/nested types without copying a second public schema.
    # Full public cross-field validation runs after composition, not on a fake caption.
    return create_model(name, __config__=deepcopy(public.model_config), **{
        key: (field.annotation, deepcopy(field))
        for key, field in public.model_fields.items() if key != "at_a_glance"
    })


ZoneBodyPageV1 = _body_model("ZoneBodyPageV1", ZoneGuideV2)
InstanceBodyPageV1 = _body_model("InstanceBodyPageV1", InstanceGuideV2)


class GuideBodyDraftPayload(EditorialModel):
    schema_version: Literal["guide_body_draft.v1"] = "guide_body_draft.v1"
    page: Annotated[ZoneBodyPageV1 | InstanceBodyPageV1, Field(discriminator="schema_version")]
    field_evidence: list[AuthorFieldEvidence]
    writer_gaps: list[WriterGap]
    lore_links: list[LoreLinkOccurrence]


class BodyProducer(EditorialModel):
    operation_id: Text
    artifact_path: Text
    output_sha256: SHA256
    phase_input_sha256: SHA256


class BodySourceFrame(EditorialModel):
    depiction_key: ID
    checked_opening_sha256: SHA256
    checked_boundary_sha256: SHA256


class PreparedBody(EditorialModel):
    schema_version: Literal["prepared_guide_body.v1"] = "prepared_guide_body.v1"
    page_id: Text
    plan_sha256: SHA256
    selection_sha256: SHA256
    policy_sha256: SHA256
    checked_opening_sha256: SHA256
    checked_boundary_sha256: SHA256
    result: GuideBodyDraftPayload
    producer: BodyProducer
    original_records: dict[str, dict[str, Any]]
    original_delivery: dict[str, Any]
    lore_targets: list[ApprovedLoreTarget]
    source_snapshot_sha256: SHA256
    field_sources: dict[str, list[SourcePointer]]
    component_sha256: SHA256


class GuideCompositionReceipt(EditorialModel):
    schema_version: Literal["guide_author_composition.v1"] = "guide_author_composition.v1"
    page_id: Text
    plan_sha256: SHA256
    selection_sha256: SHA256
    caption_component_sha256: SHA256
    body_component_sha256: SHA256
    caption_producer: dict[str, Any]
    body_producer: BodyProducer
    field_owners: dict[str, Literal["caption", "body"]]
    assembled_payload_sha256: SHA256


class GuideCompositionReceiptV2(GuideCompositionReceipt):
    schema_version: Literal["guide_author_composition.v2"] = "guide_author_composition.v2"
    caption_return: GuideArtifactBinding
    retained_effective_body_links_sha256: SHA256


class GuideCompositionReceiptWeb(GuideCompositionReceipt):
    """Fresh web AAG and the existing independently sourced body."""
    schema_version: Literal["guide_author_composition.web.v1"] = "guide_author_composition.web.v1"
    aag_result_sha256: SHA256
    safety_context_sha256: SHA256


def body_authored_fields(page: BaseModel) -> dict[str, str]:
    """The same authored leaves as a public page, with no caption placeholder."""
    result: dict[str, str] = {}
    plain_keys = {"name", "heading", "title", "type_label", "giver_name"}

    def walk(value: Any, path: str) -> None:
        if isinstance(value, RichText):
            if value.segments:
                raise ValueError("Body writer must leave rich link segments empty")
            result[path + "/text"] = value.text
        elif isinstance(value, BaseModel):
            for key in type(value).model_fields:
                item = getattr(value, key)
                if key in plain_keys and isinstance(item, str):
                    result[path + "/" + key] = item
                else:
                    walk(item, path + "/" + key)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, path + "/" + str(index))

    if page.references:
        raise ValueError("Body writer must leave references empty")
    walk(page, "")
    return result


def _body_selection(page: BaseModel, expected: GuideSelection) -> GuideSelection:
    zone = page.schema_version == "zone_guide.v2"
    return GuideSelection(
        page_id=page.zone_id if zone else page.instance_id, name=page.name, wiki_url=page.wiki_url,
        parent_zone_id=None if zone else page.parent_zone_id,
        landmarks=[_landmark_spec(item) for item in page.landmarks] if zone else [],
        story_invitations=[_story_spec(item) for item in page.story_invitations] if zone else [],
        characters=[] if zone else [_character_spec(item) for item in page.characters],
        inventory_complete=expected.inventory_complete, inventory_gaps=expected.inventory_gaps,
    )


def _structure(value: GuideSelection) -> dict[str, Any]:
    raw = value.model_dump(mode="json")
    for key in ("landmarks", "story_invitations", "characters"):
        raw[key] = sorted(raw[key], key=lambda item: item["id"])
    return raw


def validate_body(payload: GuideBodyDraftPayload, *, selection: GuideSelection,
                  plan: PreparedGuidePlan, library: Any,
                  original_records: dict[str, dict[str, Any]],
                  lore_targets: list[ApprovedLoreTarget] | None = None) -> None:
    payload = GuideBodyDraftPayload.model_validate(payload.model_dump(mode="json"))
    validate_original_records(library, original_records)
    if (plan.selection_sha256 != digest(selection.model_dump(mode="json"))
            or plan.plan_sha256 != digest(plan.plan.model_dump(mode="json"))
            or plan.plan.page_id != selection.page_id):
        raise ValueError("Body requires the exact accepted selection and plan")
    observed, expected = _structure(_body_selection(payload.page, selection)), _structure(selection)
    for actual in observed["characters"]:
        selected = next((item for item in expected["characters"] if item["id"] == actual["id"]), None)
        if selected is None:
            continue
        for key in ("default_identity", "revealed_identity"):
            if actual[key] is not None and selected[key] is not None:
                if actual[key]["name"] in {selected[key]["name"], *selected[key]["approved_names"]}:
                    actual[key]["name"] = selected[key]["name"]
            if actual[key] is not None:
                actual[key].pop("approved_names", None)
            if selected[key] is not None:
                selected[key].pop("approved_names", None)
    if not _same_selected_structure(observed, expected,
            library=library, offered_evidence_ids=original_records):
        raise ValueError("Body changed selected identity, map, role, disclosure or navigation")
    for collection in ("history_sections", "landmarks", "story_invitations", "characters"):
        rows = getattr(payload.page, collection, [])
        if len({item.id for item in rows}) != len(rows):
            raise ValueError("Body duplicates " + collection)
    if [item.id for item in payload.page.history_sections] != [item.id for item in plan.plan.chapters]:
        raise ValueError("Body changed planned chapter identity/order")
    fields = body_authored_fields(payload.page)
    supplied = {item.field_path: item for item in payload.field_evidence}
    duplicate = [key for key, count in Counter(item.field_path for item in payload.field_evidence).items() if count > 1]
    urls = {"/wiki_url"}
    for collection in ("landmarks", "story_invitations"):
        urls.update(f"/{collection}/{i}/wiki_url" for i, item in enumerate(getattr(payload.page, collection, []))
                    if item.wiki_url is not None)
    for i, actor in enumerate(getattr(payload.page, "characters", [])):
        urls.update(f"/characters/{i}/{view}/wiki_url" for view in ("default", "revealed")
                    if getattr(actor, view) is not None and getattr(actor, view).wiki_url is not None)
    if duplicate or set(fields) - set(supplied) or set(supplied) - set(fields) - urls:
        raise ValueError("Body evidence must cover exactly its authored fields without duplicates")
    for item in payload.field_evidence:
        _evidence(library, item.evidence_ids, original_records)
    if any(item.field_path not in fields for item in payload.lore_links):
        raise ValueError("Body links must belong to its actual authored fields; no caption authority")
    # A gap reports a problem; it does not grant authority to edit its target.
    # Keep section-level reports (and their material blockers) as whole binding does.
    from pipeline.research.guide_prose_repair import _at_pointer

    page_value = payload.page.model_dump(mode="json")
    for gap in payload.writer_gaps:
        try:
            if any(part.isdigit() and (not part.isascii() or str(int(part)) != part)
                    for part in gap.field_path.split("/")):
                raise ValueError("Noncanonical body index")
            _at_pointer(page_value, gap.field_path)
        except ValueError:
            raise ValueError("Body gap target must exist inside its body; no caption authority") from None
        _evidence(library, gap.evidence_ids, original_records)
    targets = {item.id: item for item in lore_targets or []}
    for link in payload.lore_links:
        if link.target_id not in targets or link.field_path not in fields:
            raise ValueError("Body link needs its own delivered approved target and authored field")
        target = targets[link.target_id]
        _evidence(library, [*target.evidence_ids, *link.context_evidence_ids], original_records)
        observed = _target_labels(target, library, target.evidence_ids)
        labels = target.labels or observed
        if (not observed or any(_lore_label_key(label) not in {_lore_label_key(x) for x in observed} for label in labels)
                or _lore_label_key(link.exact_phrase) not in {_lore_label_key(label) for label in labels}
                or link.target_uri not in {None, target.wiki_url}):
            raise ValueError("Body link lacks an exact approved original label/destination")
        if link.exact_phrase not in fields[link.field_path]:
            raise ValueError("Body link phrase is absent from its actual final field")


def _component_hash(prepared: PreparedBody) -> str:
    return digest(prepared.model_dump(mode="json", exclude={"component_sha256"}))


def body_policy_sha256() -> str:
    from pipeline.research.guide_prompts import POLICY

    return digest({"version": "guide_body.v1", "instruction": BODY_WRITE_INSTRUCTION, "shared": POLICY})


def _body_frame(packet: dict[str, Any]) -> BodySourceFrame:
    # The public writer's brief/boundary may be a narrower view of the source
    # owner's decisions. These explicit hashes retain that original authority;
    # comparing a derived boundary to the caption's original would conflate them.
    return BodySourceFrame.model_validate(packet.get("checked_source_frame"))


def finalize_body(phase: Any, *, selection: GuideSelection, plan: PreparedGuidePlan,
                  library: Any, lore_targets: list[ApprovedLoreTarget] | None = None) -> PreparedBody:
    payload = GuideBodyDraftPayload.model_validate(phase.payload.model_dump(mode="json"))
    records = phase_original_records(phase)
    validate_body(payload, selection=selection, plan=plan, library=library, original_records=records,
                  lore_targets=lore_targets)
    if not phase.artifact_path:
        raise ValueError("Body needs its actual accepted native phase artifact")
    history = getattr(phase, "delivered_history", None) or phase.history
    if not history or history[0].get("role") != "user":
        raise ValueError("Body needs its exact actual writer packet")
    packet = history[0]["content"]
    packet = json.loads(packet) if isinstance(packet, str) else packet
    frame = _body_frame(packet)
    if frame.depiction_key != plan.plan.depiction_key:
        raise ValueError("Body packet's checked source frame differs from its plan")
    if original_delivery_receipt(packet_original_records(packet)) != original_delivery_receipt(records):
        raise ValueError("Body phase originals differ from its actual writer packet")
    result = PreparedBody(page_id=selection.page_id, plan_sha256=plan.plan_sha256,
        selection_sha256=plan.selection_sha256, policy_sha256=body_policy_sha256(), result=payload,
        checked_opening_sha256=frame.checked_opening_sha256, checked_boundary_sha256=frame.checked_boundary_sha256,
        producer=BodyProducer(operation_id=phase.operation_id, artifact_path=phase.artifact_path,
            output_sha256=digest(payload.model_dump(mode="json")),
            phase_input_sha256=digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None})),
        original_records=records, original_delivery=original_delivery_receipt(records), lore_targets=lore_targets or [],
        source_snapshot_sha256=_source_snapshot(library, records),
        field_sources={row.field_path: [pointer.model_dump(mode="json") for pointer in
                       _evidence(library, row.evidence_ids, records)] for row in payload.field_evidence},
        component_sha256="0" * 64)
    result.component_sha256 = _component_hash(result)
    return result


def assemble_guide(body: PreparedBody, caption: Any, *, assignment: Any,
                   selection: GuideSelection, plan: PreparedGuidePlan, library: Any,
                   lore_targets: list[ApprovedLoreTarget], source_packet: dict[str, Any],
                   caption_return: Any = None,
                   caption_return_binding: GuideArtifactBinding | None = None,
                   retained_context: Any = None, prose_request: Any = None) -> tuple[Any, GuideCompositionReceipt]:
    if (body.component_sha256 != _component_hash(body)
            or body.page_id != selection.page_id or body.plan_sha256 != plan.plan_sha256
            or body.selection_sha256 != plan.selection_sha256 or body.policy_sha256 != body_policy_sha256()
            or body.producer.output_sha256 != digest(body.result.model_dump(mode="json"))
            or body.original_delivery != original_delivery_receipt(body.original_records)
            or body.source_snapshot_sha256 != _source_snapshot(library, body.original_records)):
        raise ValueError("Body component or delivered originals changed")
    validate_body(body.result, selection=selection, plan=plan, library=library,
                  original_records=body.original_records, lore_targets=body.lore_targets)
    if getattr(caption, "schema_version", None) == "aag_web_component.v1":
        if caption_return is not None or caption_return_binding is not None:
            raise ValueError("Fresh AAG cannot use a legacy caption-return recipe")
        return _assemble_web_guide(body, caption, assignment=assignment, selection=selection,
            plan=plan, library=library, lore_targets=lore_targets, source_packet=source_packet, retained_context=retained_context, prose_request=prose_request)
    if caption.schema_version in {"prepared_aag_caption.v2", "prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
        from pipeline.research.guide_aag_caption import validate_aag_caption
        from pipeline.research.models import Depiction

        validate_aag_caption(caption, library=library, brief=assignment)
        caption_frame = caption.package.frame
        checked_opening = Depiction.model_validate(caption_frame["checked_opening"])
        checked_boundary_sha256 = caption_frame["checked_boundary_sha256"]
        depiction_key = caption.package.depiction_key
        if caption_return is not None or caption_return_binding is not None:
            raise ValueError("Descriptive-stage captions cannot use the legacy caption-return recipe")
    elif caption.schema_version == "prepared_caption.v1":
        validate_caption_reuse(caption, assignment=assignment, library=library)
        checked_opening = assignment.checked_opening
        checked_boundary_sha256 = assignment.checked_boundary_sha256
        depiction_key = assignment.depiction_key
    else:
        raise ValueError("Unknown caption component contract")
    if (not caption.ready or caption.result.text is None or caption.result.page_id != body.page_id
            or depiction_key != plan.plan.depiction_key
            or body.checked_opening_sha256 != digest(checked_opening.model_dump(mode="json"))
            or body.checked_boundary_sha256 != checked_boundary_sha256):
        raise ValueError("Composition requires two ready components for the same page")
    expected_sources = {row.field_path: _evidence(library, row.evidence_ids, body.original_records)
                        for row in body.result.field_evidence}
    if body.field_sources != expected_sources:
        raise ValueError("Body component field proof differs from its own original delivery")
    allowed_targets = {target.id: target for target in [*body.lore_targets, *assignment.approved_lore_targets]}
    for target in [*body.lore_targets, *assignment.approved_lore_targets]:
        if allowed_targets[target.id] != target:
            raise ValueError("Components contain conflicting lore targets")
    if {target.id: target for target in lore_targets} != allowed_targets:
        raise ValueError("Composition cannot add or drop component-approved lore targets")
    page = body.result.page.model_dump(mode="json")
    page["at_a_glance"] = {"text": caption.result.text, "segments": []}
    body_links = body.result.lore_links
    if (caption_return is None) != (caption_return_binding is None):
        raise ValueError("Caption return composition needs its qualified result and explicit receipt")
    if caption_return is not None:
        from pipeline.research.guide_caption import QualifiedCaptionReturn

        if not isinstance(caption_return, QualifiedCaptionReturn):
            raise ValueError("Caption return composition requires qualified domain proof")
        caption_return.validate()
        if (caption_return.retained_body != body or caption_return.prepared_caption != caption
                or caption_return.revised_assignment != assignment):
            raise ValueError("Caption composition changed its retained body or actual new caption")
        body_links = list(caption_return.prior_effective_body_links)
    draft = AuthorDraftPayload(page=page, field_evidence=[*body.result.field_evidence, *caption.field_evidence],
        writer_gaps=[*body.result.writer_gaps, *caption.result.writer_gaps],
        lore_links=[*body_links, *caption.result.lore_links])
    caption_records = {item["evidence_id"]: item for item in assignment.source_records}
    if caption.schema_version in {"prepared_aag_caption.v2", "prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
        # Thin writer records intentionally omit private metadata. Assembly has
        # already verified each literal crop; restore its canonical metadata
        # privately so a whole-span crop can share an ID with the body's read.
        caption_records = {eid: {k: v for k, v in library.record(eid).items() if k != "pointer"}
            for eid in caption_records}
    records = merge_original_records(body.original_records, caption_records)
    source_packet = {**source_packet, "source_records": [records[key] for key in sorted(records)]}
    for key in ("units", "registry_evidence", "orientation", "aag_visual_component"):
        source_packet.pop(key, None)
    bound = bind_author_prose(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=records, lore_targets=lore_targets, source_packet=source_packet,
        retained_requirements=retained_context.requirements_for(draft, prose_request) if retained_context is not None else None,
        **({"aag_caption": caption} if caption.schema_version in {"prepared_aag_caption.v3", "prepared_aag_caption.v4"}
            and getattr(assignment, "visual_observations", []) else {}))
    receipt = GuideCompositionReceipt(page_id=body.page_id, plan_sha256=plan.plan_sha256,
        selection_sha256=plan.selection_sha256, caption_component_sha256=caption.component_sha256,
        body_component_sha256=body.component_sha256,
        caption_producer=caption.producer.model_dump(mode="json"), body_producer=body.producer,
        field_owners={**{key: "body" for key in body_authored_fields(body.result.page)}, CAPTION_FIELD: "caption"},
        assembled_payload_sha256=digest(draft.model_dump(mode="json")))
    if caption_return is not None:
        receipt = GuideCompositionReceiptV2.model_validate({**receipt.model_dump(mode="json"),
            "schema_version": "guide_author_composition.v2", "caption_return": caption_return_binding,
            "retained_effective_body_links_sha256": digest([row.model_dump(mode="json") for row in body_links])})
    return bound, receipt


def _assemble_web_guide(body: PreparedBody, caption: Any, *, assignment: Any,
        selection: GuideSelection, plan: PreparedGuidePlan, library: Any,
        lore_targets: list[ApprovedLoreTarget], source_packet: dict[str, Any], retained_context: Any = None, prose_request: Any = None) -> tuple[Any, GuideCompositionReceiptWeb]:
    from pipeline.aag.guide_adapter import validate_web_component

    validate_web_component(caption)
    if (assignment != caption.assignment or caption.page_id != body.page_id
            or assignment.depiction_key != plan.plan.depiction_key
            or body.checked_opening_sha256 != digest(assignment.checked_opening)
            or body.checked_boundary_sha256 != assignment.checked_boundary_sha256):
        raise ValueError("Fresh AAG and body do not share the checked page/depiction/safety frame")
    expected_sources = {row.field_path: _evidence(library, row.evidence_ids, body.original_records)
                        for row in body.result.field_evidence}
    if body.field_sources != expected_sources:
        raise ValueError("Body component proof differs from its own original delivery")
    if {target.id: target for target in lore_targets} != {target.id: target for target in body.lore_targets}:
        raise ValueError("Fresh AAG composition cannot alter the body's lore targets")
    page = body.result.page.model_dump(mode="json")
    page["at_a_glance"] = {"text": caption.result.text, "segments": []}
    draft = AuthorDraftPayload(page=page, field_evidence=list(body.result.field_evidence),
        writer_gaps=list(body.result.writer_gaps), lore_links=list(body.result.lore_links))
    packet = {**source_packet, "source_records": [body.original_records[key] for key in sorted(body.original_records)]}
    for key in ("units", "registry_evidence", "orientation", "aag_visual_component", "aag_web_component"):
        packet.pop(key, None)
    bound = bind_author_prose(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=body.original_records, lore_targets=lore_targets,
        source_packet=packet, aag_caption=caption,
        retained_requirements=retained_context.requirements_for(draft, prose_request) if retained_context is not None else None)
    receipt = GuideCompositionReceiptWeb(page_id=body.page_id, plan_sha256=plan.plan_sha256,
        selection_sha256=plan.selection_sha256, caption_component_sha256=caption.component_sha256,
        body_component_sha256=body.component_sha256,
        caption_producer={"kind": "aag_web_result", "path": caption.result_path,
            "raw_sha256": caption.result_raw_sha256}, body_producer=body.producer,
        field_owners={**{key: "body" for key in body_authored_fields(body.result.page)}, CAPTION_FIELD: "caption"},
        assembled_payload_sha256=digest(draft.model_dump(mode="json")),
        aag_result_sha256=digest(caption.web_result),
        safety_context_sha256=digest(assignment.safety_context))
    return bound, receipt


BODY_WRITE_INSTRUCTION = "\n\n".join((
    """Write the guide body, not At a Glance. Return only GuideBodyDraftPayload.
The caption is owned by another producer; do not return it, its evidence, gaps
or links. Keep selected metadata, maps, audience, roles, identities, disclosure,
navigation and planned chapter identities/order exact. When prior_manuscript and
allowed_prose_fields are supplied, revise only those allowed body fields and
retain all other text, original evidence and link intentions exactly. An allowed
field does not authorize deleting a necessary source-backed prior-action condition.
Review advice is not factual proof or permission to reveal future developments.
Use the accepted public meanings and section assignments; researched optional
detail is not another coverage obligation. Introduce enough identity, cause and
consequence to follow each retained development, avoiding biography and procedure.
Leave references and RichText.segments empty. Supply original evidence for every
authored string, with actual final JSON-pointer paths, and propose lore links
separately using exact visible phrases and approved target IDs. Missing proof or
safe meaning is a writer_gap, never a reason to invent context. Never turn game
progress/phase visibility into in-world perception or magic. Necessary in-world
access conditions remain; engine activation bookkeeping stays private.""",
    IN_WORLD_VOICE_POLICY, HISTORY_SECTION_POLICY, HISTORY_CLARITY_POLICY,
    CHAPTER_TITLE_POLICY, STORY_INVITATION_POLICY, CHARACTER_PORTRAIT_POLICY, PLOT_SPOILER_POLICY,
))


def body_phase(run: Any, *, selection: GuideSelection, prepared_plan: PreparedGuidePlan,
               packet: dict[str, Any], max_turns: int, name: str,
               semantic_validator: Any = None) -> Any:
    if type(max_turns) is not int or max_turns <= 0:
        raise ValueError("Body needs a positive bounded turn allowance")
    if (prepared_plan.plan.page_id != selection.page_id
            or prepared_plan.selection_sha256 != digest(selection.model_dump(mode="json"))
            or prepared_plan.plan_sha256 != digest(prepared_plan.plan.model_dump(mode="json"))):
        raise ValueError("Body requires the exact frozen selection and plan")
    if _body_frame(packet).depiction_key != prepared_plan.plan.depiction_key:
        raise ValueError("Body packet's checked source frame differs from its plan")
    projected, audit = writer_packet_projection({**packet,
        "guide_selection": selection.model_dump(mode="json"),
        "summary_field_assignment": summary_field_assignment(selection),
        "prepared_plan": prepared_plan.model_dump(mode="json"),
        "planned_field_evidence_paths": {
            kind: [path for path in paths if path != CAPTION_FIELD]
            for kind, paths in planned_field_evidence_paths(selection, prepared_plan).items()}},
        library=run.library, audit_path=f"editorial/{selection.page_id}/{name}-metadata-audit.json")
    run.save(f"editorial/{selection.page_id}/{name}-metadata-audit.json", audit)
    records = packet_original_records(projected)
    targets = [ApprovedLoreTarget.model_validate(item) for item in packet.get("approved_lore_targets", [])]

    def validate(value: Any, ids: set[str]) -> None:
        validate_body(value, selection=selection, plan=prepared_plan, library=run.library,
                      original_records=records, lore_targets=targets)
        if semantic_validator is not None:
            semantic_validator(value, ids)

    return run.phase(selection.page_id, name, f"{selection.page_id}-writer", GuideBodyDraftPayload,
        BODY_WRITE_INSTRUCTION, projected, terminal="submit_guide_body", max_turns=max_turns,
        source_tools=False, semantic_validator=validate)
