"""Two real, separately scoped model reviews of one descriptive caption.

Both full and isolated callers use these packet builders and phase calls.
Private evidence never reaches the text-only style role. Stored result hashes
check consistency; bundle import must additionally authenticate native origins.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from pipeline.contracts.guide_v2 import SHA256, PageID
from pipeline.evaluation.aag import (
    AAG_EDITORIAL_REVIEW_SHA256,
    AAG_FIELD,
    AAG_PLACE_REVIEW_SHA256,
    AAG_REVIEW_BASE_POLICY,
    AAG_REVIEW_SHA256,
    SOURCE_CRITERIA,
    AagSourceAssessment,
    AagSourceAssessmentV2,
    AagSourceAssessmentV3,
    AagStyleAssessment,
    AagStyleAssessmentV2,
    aag_review_profile,
    caption_digest,
    descriptive_adequacy_passed,
    source_safe,
    style_passed,
    validate_source_assessment,
    validate_style_assessment,
)
from pipeline.research.guide_aag_contracts import (
    AagPhaseOrigin,
    DescriptiveResearchPackageV2,
    DescriptiveWriterBriefV1,
    aag_review_originals,
    authenticate_aag_phase,
    phase_origin,
    validate_aag_brief,
)
from pipeline.research.guide_delivery import (
    merge_original_records,
    original_delivery_receipt,
    packet_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.models import EditorialModel
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest


class AagSourceReviewRecord(EditorialModel):
    payload: Annotated[AagSourceAssessment | AagSourceAssessmentV2 | AagSourceAssessmentV3, Field(discriminator="schema_version")]
    producer: AagPhaseOrigin

    @property
    def source_safe(self) -> bool:
        return source_safe(self.payload)


class AagStyleReviewRecord(EditorialModel):
    payload: Annotated[AagStyleAssessment | AagStyleAssessmentV2, Field(discriminator="schema_version")]
    producer: AagPhaseOrigin


class PreparedAagReview(EditorialModel):
    schema_version: Literal["prepared_aag_review.v1"] = "prepared_aag_review.v1"
    scope: Literal["at_a_glance"] = "at_a_glance"
    page_id: PageID
    caption_component_sha256: SHA256
    package_sha256: SHA256
    brief_sha256: SHA256
    profile_sha256: SHA256
    source_review: AagSourceReviewRecord
    style_review: AagStyleReviewRecord
    source_safe: bool
    passed: bool
    status: Literal["pass", "revise", "blocked"]
    review_sha256: SHA256

    @model_validator(mode="after")
    def truthful_status(self):
        safe = self.source_review.source_safe
        passed = safe and style_passed(self.style_review.payload) and descriptive_adequacy_passed(self.source_review.payload)
        status = "pass" if passed else "revise" if safe else "blocked"
        if (self.source_safe, self.passed, self.status) != (safe, passed, status):
            raise ValueError("AAG review status differs from its separate judgments")
        if (self.schema_version == "prepared_aag_review.v2") != (self.profile_sha256 == AAG_PLACE_REVIEW_SHA256):
            raise ValueError("Prepared AAG review schema differs from its profile")
        if self.review_sha256 != digest(self.model_dump(mode="json", exclude={"review_sha256"})):
            raise ValueError("Prepared AAG review changed")
        return self


class PreparedAagReviewV2(PreparedAagReview):
    schema_version: Literal["prepared_aag_review.v2"] = "prepared_aag_review.v2"


def decode_aag_review(value: dict[str, Any]) -> PreparedAagReview | PreparedAagReviewV2:
    models = {"prepared_aag_review.v1": PreparedAagReview, "prepared_aag_review.v2": PreparedAagReviewV2}
    if value.get("schema_version") not in models:
        raise ValueError("Unknown prepared AAG review version")
    return models[value["schema_version"]].model_validate_json(json.dumps(value))


def _caption(caption: Any, package: DescriptiveResearchPackageV2,
        brief: DescriptiveWriterBriefV1, library: Any) -> str:
    from pipeline.research.guide_aag_caption import validate_aag_caption

    validate_aag_brief(brief, package=package, library=library)
    validate_aag_caption(caption, package=package, brief=brief, library=library)
    if not caption.ready or caption.result.text is None:
        raise ValueError("Only a ready actual AAG caption can be reviewed")
    return caption.result.text


def _policy() -> dict[str, str]:
    return {"profile": "aag_review", "sha256": digest(AAG_REVIEW_BASE_POLICY)}


def _profile_sha256(package: Any) -> str:
    return (AAG_PLACE_REVIEW_SHA256 if package.schema_version == "descriptive_research_package.v4"
        else AAG_EDITORIAL_REVIEW_SHA256 if package.schema_version == "descriptive_research_package.v3"
        else AAG_REVIEW_SHA256)


def _visual_rows(values: Any) -> list[dict[str, Any]]:
    return [v.model_dump(mode="json") if hasattr(v, "model_dump") else v for v in values]


def _visual_validation(packet: dict[str, Any]) -> dict[str, Any]:
    return {"visual_observations": {r["id"]: r for r in packet.get("visual_observations", [])},
        "writer_visual_observations": {r["id"]: r for r in packet.get("writer_visual_observations", [])}}


def _source_model(profile_sha256: str) -> Any:
    return (AagSourceAssessmentV3 if profile_sha256 == AAG_PLACE_REVIEW_SHA256
        else AagSourceAssessmentV2 if profile_sha256 == AAG_EDITORIAL_REVIEW_SHA256 else AagSourceAssessment)


def _style_model(profile_sha256: str) -> Any:
    return AagStyleAssessmentV2 if profile_sha256 == AAG_PLACE_REVIEW_SHA256 else AagStyleAssessment


def _reader_payload(reader_review: AagStyleReviewRecord | None, *, text: str,
        package: Any) -> dict[str, Any]:
    if reader_review is None or not isinstance(reader_review.payload, AagStyleAssessmentV2):
        raise ValueError("Place source review requires the pinned caption-only reader interpretation")
    validate_style_assessment(reader_review.payload, text=text)
    if reader_review.payload.profile_sha256 != _profile_sha256(package):
        raise ValueError("Pinned AAG reader interpretation belongs to another profile")
    packet = style_review_packet(text=text, page_name=package.page_name, page_kind=package.page_kind,
        profile_sha256=reader_review.payload.profile_sha256)
    producer = reader_review.producer
    payload = reader_review.payload.model_dump(mode="json")
    if (producer.role != "style_review" or producer.output_sha256 != digest(payload)
            or producer.phase_input_sha256 != digest({"packet": packet,
                "prior_history": None, "authorized_registry_corrections": None})
            or producer.original_delivery != original_delivery_receipt({})):
        raise ValueError("Pinned AAG reader interpretation differs from its caption-only request")
    return payload


def source_review_packet(*, caption: Any, package: DescriptiveResearchPackageV2,
        brief: DescriptiveWriterBriefV1, library: Any,
        current_frame: dict[str, Any] | None = None,
        current_originals: Mapping[str, dict[str, Any]] | None = None,
        reader_review: AagStyleReviewRecord | None = None,
        safety_only: bool = False) -> dict[str, Any]:
    """Build checking context; safety_only carries no editorial reader judgment.

    Whole-guide visual consumers can hold a caption without its section review.
    Normal section review and prepared replay always use the reader-required path.
    """
    text = _caption(caption, package, brief, library)
    records = aag_review_originals(package, brief, library=library)
    if (current_frame is None) != (current_originals is None):
        raise ValueError("AAG current-frame recheck needs its actual original delivery")
    if current_frame is not None:
        # The caller supplies its already authenticated current ready basis.
        # A different place/opening is new research, not a binding-only recheck.
        static = set(package.frame) - {"constraints", "checked_boundary_sha256"}
        if set(current_frame) != set(package.frame) or any(
                current_frame[k] != package.frame[k] for k in static):
            raise ValueError("AAG current-frame recheck changed the place or opening")
        needed = referenced_evidence(current_frame)
        extra = merge_original_records({eid: row for eid, row in (current_originals or {}).items() if eid in needed})
        validate_original_records(library, extra)
        records = merge_original_records(records, extra)
        if needed - records.keys():
            raise ValueError("AAG current-frame recheck lacks original proof")
    # Deliver originals once. The brief retains its exact notes and delivery ID
    # inventory; source records are the same literal objects in the root corpus.
    writer_sources = {eid: row["text"] for eid, row in
        packet_original_records(brief.model_dump(mode="json")).items()}
    targets = {target.id: target for target in brief.approved_lore_targets}
    links = [{**link.model_dump(mode="json"), "compiled_uri":
        link.target_uri or targets[link.target_id].wiki_url} for link in caption.result.lore_links]
    context = {"page_id": package.page_id, "page_kind": package.page_kind,
        "page_name": package.page_name, "package_sha256": package.package_sha256,
        "brief_sha256": brief.brief_sha256, "checked_frame": package.frame,
        "current_frame": current_frame,
        "accepted_notes": [n.model_dump(mode="json") for n in package.accepted_notes],
        "writer_brief": brief.model_dump(mode="json", exclude={"source_records"}),
        "writer_excerpt_texts": writer_sources,
        "public_caption": {"field": AAG_FIELD, "text": text, "lore_links": links},
        "source_records": list(records.values())}
    profile = aag_review_profile(_profile_sha256(package))
    if profile["sha256"] in {AAG_EDITORIAL_REVIEW_SHA256, AAG_PLACE_REVIEW_SHA256}:
        # The source role sees private proof, but only the selected writer
        # observations/passages can authorize public assertions.
        if profile["sha256"] == AAG_EDITORIAL_REVIEW_SHA256:
            selected = set(package.selected_note_keys)
            context["accepted_notes"] = [n.model_dump(mode="json") for n in package.accepted_notes if n.key in selected]
        else:
            context.update(place_understanding=package.accepted_understanding.model_dump(mode="json"),
                research_adequacy=package.assessment.descriptive_adequacy,
                research_adequacy_reason=package.assessment.adequacy_reason,
                limitations=package.limitations)
            if safety_only:
                context.update(review_scope="source_safety_only", editorial_comparison_performed=False)
            else:
                context["reader_review"] = _reader_payload(reader_review, text=text, package=package)
        context.update(visual_observations=_visual_rows(getattr(package, "visual_observations", [])),
            writer_visual_observations=_visual_rows(getattr(brief, "visual_observations", [])),
            image_assets=_visual_rows(getattr(package, "image_assets", [])),
            image_applicabilities=_visual_rows(getattr(package, "image_applicabilities", [])),
            image_deliveries=_visual_rows(getattr(package, "image_deliveries", [])))
        if package.image_assets:
            from pipeline.research.visual_evidence import resolve_image_witnesses

            context["image_witnesses"] = resolve_image_witnesses(package.image_applicabilities,
                package.image_assets, originals=packet_original_records(package.model_dump(mode="json")),
                store=library.store)
    return {**context, "caption_sha256": caption_digest(text), "context_sha256": digest(context),
        "profile_sha256": profile["sha256"], "review_profile": profile["version"],
        "source_criteria": list(SOURCE_CRITERIA), "generation_policy": _policy()}


def style_review_packet(*, text: str, page_name: str, page_kind: str,
        profile_sha256: str = AAG_REVIEW_SHA256) -> dict[str, Any]:
    profile = aag_review_profile(profile_sha256)
    return {"page_name": page_name, "page_kind": page_kind,
        "caption": {"field": AAG_FIELD, "text": text},
        "caption_sha256": caption_digest(text), "profile_sha256": profile["sha256"],
        "review_profile": profile["version"], "score_anchors": profile["score_anchors"].copy(),
        "generation_policy": _policy()}


def _actual_origin(run: Any, phase: Any, *, role: str,
        packet: dict[str, Any]) -> AagPhaseOrigin:
    actual = phase_original_records(phase)
    expected = packet_original_records(packet)
    if actual != expected:
        raise ValueError("AAG review original delivery differs from its exact packet")
    _validate_review_images(packet, run.directory, phase.operation_id)
    return phase_origin(phase, role=role, packet=packet,
        run_id=run.manifest["frozen"]["run_id"])


def _validate_review_images(packet: dict[str, Any], directory: Any, operation_id: str) -> None:
    if not packet.get("image_assets"):
        return
    from pipeline.research.visual_evidence import image_delivery_from_operation

    receipt = image_delivery_from_operation(directory, operation_id)
    delivered = [(r.asset_id, r.bytes_sha256) for r in receipt.attachments]
    expected = [(r["id"], r["bytes_sha256"]) for r in packet["image_assets"]]
    if delivered != expected:
        raise ValueError("AAG source reviewer did not receive the exact bound images")


def review_at_a_glance_source(run: Any, *, caption: Any,
        package: DescriptiveResearchPackageV2, brief: DescriptiveWriterBriefV1,
        max_turns: int, name_prefix: str = "aag-review",
        current_frame: dict[str, Any] | None = None,
        current_originals: Mapping[str, dict[str, Any]] | None = None,
        reader_review: AagStyleReviewRecord | None = None) -> AagSourceReviewRecord:
    if type(max_turns) is not int or max_turns < 1:
        raise ValueError("AAG review needs a positive existing phase allowance")
    packet = source_review_packet(caption=caption, package=package, brief=brief, library=run.library,
        current_frame=current_frame, current_originals=current_originals, reader_review=reader_review)
    sources = {eid: row["text"] for eid, row in packet_original_records(packet).items()}
    profile = aag_review_profile(packet["profile_sha256"])
    model = _source_model(profile["sha256"])
    image_kwargs = {}
    if packet.get("image_assets"):
        from pipeline.research.visual_evidence import ImageAssetV1, image_attachments

        image_kwargs["image_attachments"] = image_attachments(
            [ImageAssetV1.model_validate(row) for row in packet["image_assets"]], run.sources.store)
        image_kwargs["visual_evidence_ids"] = tuple(row["id"] for row in packet["visual_observations"])
    phase = run.phase(package.page_id, name_prefix + "-source", package.page_id + "-review",
        model, profile["source_instruction"], packet, terminal="submit_aag_source_review",
        max_turns=max_turns, source_tools=False, policy_profile="aag_review",
        semantic_validator=lambda result, ids: validate_source_assessment(result,
            text=caption.result.text, context_sha256=packet["context_sha256"], sources=sources,
            writer_sources=packet["writer_excerpt_texts"], **_visual_validation(packet)), **image_kwargs)
    value = model.model_validate_json(phase.payload.model_dump_json())
    validate_source_assessment(value, text=caption.result.text, context_sha256=packet["context_sha256"],
        sources=sources, writer_sources=packet["writer_excerpt_texts"], **_visual_validation(packet))
    return AagSourceReviewRecord(payload=value,
        producer=_actual_origin(run, phase, role="source_review", packet=packet))


def review_at_a_glance(run: Any, *, caption: Any,
        package: DescriptiveResearchPackageV2, brief: DescriptiveWriterBriefV1,
        max_turns: int, name_prefix: str = "aag-review") -> PreparedAagReview:
    place = _profile_sha256(package) == AAG_PLACE_REVIEW_SHA256
    # Historical profiles retain their original call order and exact requests.
    source = None if place else review_at_a_glance_source(run, caption=caption, package=package, brief=brief,
        max_turns=max_turns, name_prefix=name_prefix)
    text = caption.result.text
    profile = aag_review_profile(_profile_sha256(package))
    packet = style_review_packet(text=text, page_name=package.page_name, page_kind=package.page_kind,
        profile_sha256=profile["sha256"])
    # A genuine source failure is still useful style-comparison evidence. Do not
    # conceal it or skip the independently scoped text-only judgment.
    style_model = _style_model(profile["sha256"])
    phase = run.phase(package.page_id, name_prefix + "-style", package.page_id + "-review",
        style_model, profile["style_instruction"], packet, terminal="submit_aag_style_review",
        max_turns=max_turns, source_tools=False, policy_profile="aag_review",
        semantic_validator=lambda result, ids: validate_style_assessment(result, text=text))
    style = AagStyleReviewRecord(payload=style_model.model_validate_json(phase.payload.model_dump_json()),
        producer=_actual_origin(run, phase, role="style_review", packet=packet))
    if place:
        source = review_at_a_glance_source(run, caption=caption, package=package, brief=brief,
            max_turns=max_turns, name_prefix=name_prefix, reader_review=style)
    safe = source.source_safe
    passed = safe and style_passed(style.payload) and descriptive_adequacy_passed(source.payload)
    values = {"schema_version": "prepared_aag_review.v2" if place else "prepared_aag_review.v1", "scope": "at_a_glance",
        "page_id": package.page_id, "caption_component_sha256": caption.component_sha256,
        "package_sha256": package.package_sha256, "brief_sha256": brief.brief_sha256,
        "profile_sha256": profile["sha256"], "source_review": source.model_dump(mode="json"),
        "style_review": style.model_dump(mode="json"), "source_safe": safe, "passed": passed,
        "status": "pass" if passed else "revise" if safe else "blocked"}
    return decode_aag_review({**values, "review_sha256": digest(values)})


def validate_prepared_aag_review(review: PreparedAagReview, *, caption: Any,
        package: DescriptiveResearchPackageV2, brief: DescriptiveWriterBriefV1, library: Any) -> None:
    value = decode_aag_review(review.model_dump(mode="json"))
    source_packet = source_review_packet(caption=caption, package=package, brief=brief, library=library,
        reader_review=value.style_review)
    if (value.page_id != package.page_id or value.caption_component_sha256 != caption.component_sha256
            or value.package_sha256 != package.package_sha256 or value.brief_sha256 != brief.brief_sha256
            or value.profile_sha256 != _profile_sha256(package)
            or value.source_review.payload.profile_sha256 != value.profile_sha256
            or value.style_review.payload.profile_sha256 != value.profile_sha256):
        raise ValueError("Prepared AAG review binds different caption, package, brief or profile")
    text = caption.result.text
    sources = {eid: row["text"] for eid, row in packet_original_records(source_packet).items()}
    validate_source_assessment(value.source_review.payload, text=text,
        context_sha256=source_packet["context_sha256"], sources=sources,
        writer_sources=source_packet["writer_excerpt_texts"], **_visual_validation(source_packet))
    validate_style_assessment(value.style_review.payload, text=text)
    for record, packet, role in ((value.source_review, source_packet, "source_review"),
            (value.style_review, style_review_packet(text=text, page_name=package.page_name,
                page_kind=package.page_kind, profile_sha256=value.profile_sha256), "style_review")):
        expected_input = digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None})
        if (record.producer.role != role or record.producer.phase_input_sha256 != expected_input
                or record.producer.output_sha256 != digest(record.payload.model_dump(mode="json"))
                or record.producer.original_delivery != original_delivery_receipt(packet_original_records(packet))):
            raise ValueError("Prepared AAG review producer or original delivery changed")


def authenticate_prepared_aag_review(review: PreparedAagReview, *, caption: Any,
        package: DescriptiveResearchPackageV2, brief: DescriptiveWriterBriefV1,
        root: Any, library: Any) -> None:
    """Authenticate stored grades against actual completed native requests."""
    validate_prepared_aag_review(review, caption=caption, package=package, brief=brief, library=library)
    packets = (
        (review.source_review, source_review_packet(caption=caption, package=package,
            brief=brief, library=library, reader_review=review.style_review), _source_model(review.profile_sha256), "submit_aag_source_review"),
        (review.style_review, style_review_packet(text=caption.result.text,
            page_name=package.page_name, page_kind=package.page_kind, profile_sha256=review.profile_sha256),
            _style_model(review.profile_sha256), "submit_aag_style_review"),
    )
    for record, packet, model, terminal in packets:
        phase = authenticate_aag_phase(record.producer, root=root, model=model, terminal=terminal,
            expected_packet=packet, expected_payload=record.payload)
        _validate_review_images(packet, root.physical_path, record.producer.operation_id)
        if phase.artifact["header"]["subject_id"] != package.page_id:
            raise ValueError("AAG review native producer belongs to another page")


def review_summary(review: PreparedAagReview) -> dict[str, Any]:
    summary = {"status": review.status, "passed": review.passed, "source_safe": review.source_safe,
        "source_gates": {g.criterion: g.state for g in review.source_review.payload.gates},
        "description_focus": review.style_review.payload.description_focus.state,
        "descriptive_impression": review.style_review.payload.descriptive_impression.score,
        "flow_economy": review.style_review.payload.flow_economy.score,
        "review_sha256": review.review_sha256, "publication_approval": False}
    if isinstance(review.source_review.payload, AagSourceAssessmentV3):
        summary["descriptive_adequacy"] = review.source_review.payload.descriptive_adequacy.model_dump(mode="json")
        summary["reader_impression"] = review.style_review.payload.reader_impression.model_dump(mode="json")
    return summary
