"""Exact saved manuscripts and their producers; these inventories grant no approval.

Paths are carried from the actual save/phase result. Revision labels never select
files, and a saved candidate never borrows a review from another manuscript.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from pipeline.contracts.guide_v2 import SHA256
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    verify_artifact_binding,
)
from pipeline.research.historical_verification import (
    exclude_current_output,
    historical_verification_operation,
)
from pipeline.research.models import EditorialModel, Text
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest


class NativeWholeDraftProducerV1(EditorialModel):
    kind: Literal["native_whole_draft"] = "native_whole_draft"
    phase: GuideArtifactBinding
    operation_id: Text
    payload_sha256: SHA256
    delivery_sha256: SHA256


class HostDerivationProducerV1(EditorialModel):
    kind: Literal["host_derivation"] = "host_derivation"
    derivation: Literal["binding_only", "targeted_assembly", "cast_role_projection"]
    predecessors: list[GuideArtifactBinding] = Field(min_length=1)
    receipt: GuideArtifactBinding


AuthoringProducer = Annotated[NativeWholeDraftProducerV1 | HostDerivationProducerV1, Field(discriminator="kind")]


class GuideSavedViewV1(EditorialModel):
    json_artifact: GuideArtifactBinding
    formatted: GuideArtifactBinding
    display_sha256: SHA256


class SavedGuideOutputV1(EditorialModel):
    schema_version: Literal["saved_guide_output.v1"] = "saved_guide_output.v1"
    page_id: Text
    revision_key: Text
    prepared_draft: GuideArtifactBinding
    page: GuideArtifactBinding
    page_sha256: SHA256
    views: dict[str, GuideSavedViewV1]

    @model_validator(mode="after")
    def six_views(self) -> Self:
        expected = {f"{faction}-{disclosure}" for faction in ("alliance", "horde", "unknown")
                    for disclosure in ("concealed", "revealed")}
        if set(self.views) != expected:
            raise ValueError("Saved output requires its six exact views")
        return self

    def row(self) -> dict[str, Any]:
        return {"page": self.page.path, "prepared_draft": self.prepared_draft.path,
                "page_sha256": self.page_sha256,
                "views": {key: {"json": view.json_artifact.path, "formatted": view.formatted.path,
                                "sha256": view.display_sha256} for key, view in self.views.items()}}


class GuideAuthoringArtifactsV1(EditorialModel):
    schema_version: Literal["guide_authoring_artifacts.v1"] = "guide_authoring_artifacts.v1"
    page_id: Text
    depiction_key: Text
    revision_key: Text
    producer: AuthoringProducer
    selection: GuideArtifactBinding
    plan_proposal: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    draft: GuideArtifactBinding
    bound_prose: GuideArtifactBinding
    saved_output: GuideArtifactBinding
    link_state: Literal["compiled", "pending"]
    effective_links: GuideArtifactBinding | None
    predecessor: GuideArtifactBinding | None = None
    derivation_receipt: GuideArtifactBinding | None = None


class HostCompositionProducerV1(EditorialModel):
    """Two native writers and a host assembly, never a whole-draft model call."""

    kind: Literal["host_composition"] = "host_composition"
    caption_assignment: GuideArtifactBinding
    prepared_caption: GuideArtifactBinding
    prepared_body: GuideArtifactBinding
    composition_receipt: GuideArtifactBinding
    assembled_draft: GuideArtifactBinding
    caption_phase: GuideArtifactBinding
    body_phase: GuideArtifactBinding
    source_reader: GuideArtifactBinding


class HostCompositionProducerV2(HostCompositionProducerV1):
    """Also retain the native descriptive research used by the caption writer."""

    kind: Literal["host_composition_descriptive"] = "host_composition_descriptive"
    caption_source_phase: GuideArtifactBinding
    caption_check_phase: GuideArtifactBinding


class HostCompositionProducerWeb(EditorialModel):
    """Independent web-result owner; no fabricated legacy caption phase."""
    kind: Literal["host_composition_web_aag"] = "host_composition_web_aag"
    prepared_caption: GuideArtifactBinding
    prepared_body: GuideArtifactBinding
    composition_receipt: GuideArtifactBinding
    assembled_draft: GuideArtifactBinding
    body_phase: GuideArtifactBinding
    source_reader: GuideArtifactBinding

    @property
    def caption_assignment(self) -> GuideArtifactBinding:
        # Historical owner-input code asks for the assignment through this
        # interface; the decoder reads the new component's explicit assignment.
        return self.prepared_caption

    @property
    def caption_phase(self) -> GuideArtifactBinding:
        # Identity comparisons only. There is deliberately no CaptionResult
        # phase field in the serialized new producer recipe.
        return self.prepared_caption


class GuideAuthoringArtifactsV2(GuideAuthoringArtifactsV1):
    schema_version: Literal["guide_authoring_artifacts.v2"] = "guide_authoring_artifacts.v2"
    producer: Annotated[HostCompositionProducerV1 | HostCompositionProducerV2 | HostCompositionProducerWeb,
        Field(discriminator="kind")]


class GuideReviewArtifactsV1(EditorialModel):
    schema_version: Literal["guide_review_artifacts.v1"] = "guide_review_artifacts.v1"
    authoring: GuideArtifactBinding | None
    saved_output: GuideArtifactBinding
    review_result: GuideArtifactBinding
    source_review: GuideArtifactBinding
    reader_reviews: list[GuideArtifactBinding] = Field(min_length=6, max_length=6)
    metadata_audit: GuideArtifactBinding | None
    page_sha256: SHA256
    selection_sha256: SHA256
    plan_sha256: SHA256
    view_sha256: dict[str, SHA256]


class GuideOutputReferenceV1(EditorialModel):
    saved: GuideArtifactBinding
    authoring: GuideArtifactBinding | None = None


class GuidePageProgressV1(EditorialModel):
    schema_version: Literal["guide_page_progress.v1"] = "guide_page_progress.v1"
    page_id: Text
    saved_outputs: list[GuideOutputReferenceV1] = Field(default_factory=list)
    selected_output: GuideOutputReferenceV1 | None = None
    completed_review: GuideArtifactBinding | None = None
    latest_stage: Text
    stage_error: dict[str, str] | None = None
    partial_artifacts: list[GuideArtifactBinding] = Field(default_factory=list)


def read_model[Record: BaseModel](reference: GuideArtifactBinding, roots: Mapping[str, Path], model: type[Record]) -> Record:
    value = verify_artifact_binding(reference, roots).value
    if model is GuideAuthoringArtifactsV1 and value.get("schema_version") == "guide_authoring_artifacts.v2":
        return GuideAuthoringArtifactsV2.model_validate_json(canonical_bytes(value))
    if model.__name__ == "PreparedGuidePlan" and value.get("schema_version") == "prepared_guide_plan.v2":
        from pipeline.research.guide_authoring import decode_prepared_guide_plan

        return decode_prepared_guide_plan(value)
    if value.get("schema_version") == "aag_web_component.v1" and model.__name__ in {"PreparedCaption", "CaptionAssignment"}:
        from pipeline.aag.guide_adapter import AagWebComponent

        component = AagWebComponent.model_validate(value)
        return component.assignment if model.__name__ == "CaptionAssignment" else component
    if model.__name__ == "CaptionAssignment" and value.get("schema_version") in {
            "descriptive_writer_brief.v1", "descriptive_writer_brief.v2", "descriptive_writer_brief.v3"}:
        from pipeline.research.guide_aag_contracts import decode_aag_brief

        return decode_aag_brief(value)
    if model.__name__ == "PreparedCaption" and value.get("schema_version") in {
            "prepared_aag_caption.v2", "prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
        from pipeline.research.guide_aag_caption import decode_aag_caption

        return decode_aag_caption(value)
    return model.model_validate_json(canonical_bytes(value))


def authoring_caption_binding(value: GuideAuthoringArtifactsV1, roots: Mapping[str, Path]) -> GuideArtifactBinding | None:
    """Carry an existing independent caption through an exact metadata derivation."""
    if isinstance(value.producer, (HostCompositionProducerV1, HostCompositionProducerWeb)):
        return value.producer.prepared_caption
    if isinstance(value.producer, HostDerivationProducerV1) and value.producer.derivation == "cast_role_projection":
        from pipeline.research.guide_cast_role_return import CastRoleAuthoringReceipt
        from pipeline.research.guide_correction_authoring import (
            parse_correction_authoring_receipt,
            resolve_historical_correction_receipt,
        )
        receipt = parse_correction_authoring_receipt(verify_artifact_binding(value.producer.receipt, roots).value)
        if receipt.schema_version == "guide_correction_authoring_receipt.v3":
            receipt = resolve_historical_correction_receipt(receipt, roots=roots).operation
        if not isinstance(receipt, CastRoleAuthoringReceipt):
            raise ValueError("Role metadata output lacks its exact retained-caption receipt")
        return receipt.retained_caption
    if isinstance(value.producer, HostDerivationProducerV1) and value.producer.derivation == "binding_only":
        from pipeline.research.guide_owner_prose import owner_prose_component_source
        source = owner_prose_component_source(value, roots)
        return source.producer.prepared_caption
    return None


def composition_bindings(producer: HostCompositionProducerV1) -> list[GuideArtifactBinding]:
    return [getattr(producer, name) for name in type(producer).model_fields if name != "kind"]


def validate_composition_frame(value: GuideAuthoringArtifactsV2, roots: Mapping[str, Path], basis: Any) -> None:
    """Bind frame metadata to the original checked owner, not its public view."""
    from pipeline.research.guide_caption import CaptionAssignment

    assignment = read_model(value.producer.caption_assignment, roots, CaptionAssignment)
    if assignment.schema_version == "aag_web_assignment.v1":
        from pipeline.aag.guide_adapter import validate_web_component
        from pipeline.research.guide_caption import PreparedCaption

        caption = read_model(value.producer.prepared_caption, roots, PreparedCaption)
        validate_web_component(caption, basis=basis, root=Path(roots[value.producer.prepared_caption.root_id]))
        opening = assignment.checked_opening
        boundary_sha256 = assignment.checked_boundary_sha256
    elif assignment.schema_version in {"descriptive_writer_brief.v1", "descriptive_writer_brief.v2", "descriptive_writer_brief.v3"}:
        from pipeline.research.guide_caption import PreparedCaption

        caption = read_model(value.producer.prepared_caption, roots, PreparedCaption)
        expected_caption = {"descriptive_writer_brief.v1": "prepared_aag_caption.v2",
            "descriptive_writer_brief.v2": "prepared_aag_caption.v3",
            "descriptive_writer_brief.v3": "prepared_aag_caption.v4"}[assignment.schema_version]
        if caption.schema_version != expected_caption or caption.brief != assignment:
            raise ValueError("Descriptive caption assignment differs from its prepared component")
        opening = caption.package.frame["checked_opening"]
        boundary_sha256 = caption.package.frame["checked_boundary_sha256"]
    else:
        opening = assignment.checked_opening.model_dump(mode="json")
        boundary_sha256 = assignment.checked_boundary_sha256
    if (opening != basis.brief.depiction.model_dump(mode="json")
            or boundary_sha256 != digest(basis.boundary.model_dump(mode="json"))
            or assignment.page_id != basis.metadata.id):
        raise ValueError("Composed writers' checked frame differs from the original source owner")


def validate_composition_owner(value: GuideAuthoringArtifactsV2, roots: Mapping[str, Path], *,
                               owner: Any, basis: Any, library: Any) -> None:
    """Recheck editorial authority and actual writer context against its owners."""
    from pipeline.research.guide_authoring import (
        PreparedGuidePlan,
        PreparedGuidePlanV2,
        decode_plan_proposal,
        finalize_guide_plan,
        owner_question_maps,
    )
    from pipeline.research.guide_public_selection_io import (
        PublicSelectionProducerReceipt,
        qualify_public_selection,
    )
    from pipeline.research.guide_writer_context import build_writer_assignment

    validate_composition_frame(value, roots, basis)
    composition = verify_artifact_binding(value.producer.composition_receipt, roots).value
    if composition.get("schema_version") == "guide_author_composition.v2":
        from pipeline.research.guide_caption import CaptionReturnReceipt
        from pipeline.research.guide_correction_contracts import (
            CaptionReturnScope,
            parse_correction_request_json,
        )

        returned = CaptionReturnReceipt.model_validate(verify_artifact_binding(
            GuideArtifactBinding.model_validate(composition["caption_return"]), roots).value)
        request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(
            GuideArtifactBinding.model_validate(returned.authority), roots).value))
        if (not isinstance(request.work_scope, CaptionReturnScope) or owner.provenance is None
                or any(getattr(request.work_scope, name) != getattr(owner.provenance.producers, name)
                    for name in ("entries", "selection_proposal", "selection"))):
            raise ValueError("Caption return scope differs from its actual qualified source and selector producers")
    plan = read_model(value.prepared_plan, roots, PreparedGuidePlan)
    if not isinstance(plan, PreparedGuidePlanV2):
        return
    native = verify_artifact_binding(value.producer.body_phase, roots).value
    packet = json.loads(native["history"][0]["content"])
    from types import SimpleNamespace

    from pipeline.research.guide_retained_authoring import load_retained_context
    retained = None
    if packet.get("retained_authoring_context") is not None:
        retained = load_retained_context(packet["retained_authoring_context"], roots=roots, library=library)
        retained.validate_current(owner, owner.selection, plan)
        public = SimpleNamespace(effective=retained.effective)
    else:
        receipt = PublicSelectionProducerReceipt.model_validate(packet.get("public_selection_producers"))
        public = qualify_public_selection(receipt, owner=owner, basis=basis, selection=owner.selection,
            library=library, roots=roots, native_origins=owner.provenance.native_origins if owner.provenance else {})
        public.validate()
        from pipeline.research.guide_correction_contracts import parse_correction_request_json
        from pipeline.research.guide_correction_inputs import _Root

        assessment_root = _Root(receipt.assessment.root_id, roots[receipt.assessment.root_id])
        assessment_authority = (parse_correction_request_json(canonical_bytes(
            assessment_root.read("correction/request.json", manifested=True)[0]))
            if "correction/request.json" in assessment_root.files else None)
        if assessment_authority is not None and assessment_authority.kind == "public_assessment_return":
            from pipeline.research.guide_component_checkpoints import (
                qualify_public_assessment_commit,
            )

            committed = qualify_public_assessment_commit(owner,
                assessment_root.read("correction/public-assessment-return.json", manifested=True)[1],
                roots=roots, library=library)
            if committed.public.receipt != receipt:
                raise ValueError("Composed public receipt differs from its actual owned reassessment")
        else:
            public_root = _Root(receipt.proposal.root_id, roots[receipt.proposal.root_id])
            if "correction/request.json" in public_root.files:
                authority = parse_correction_request_json(canonical_bytes(public_root.read("correction/request.json", manifested=True)[0]))
                if authority.kind == "public_selection_return":
                    from pipeline.research.guide_public_selection_io import (
                        qualify_public_return_commit,
                    )
                    committed = qualify_public_return_commit(owner,
                        public_root.read("correction/public-selection-return.json", manifested=True)[1], roots=roots, library=library)
                    if committed.public.receipt != receipt:
                        raise ValueError("Composed public receipt differs from its actual owned return")
    if packet.get("writer_context", {}).get("effective_public_obligations") != public.effective.packet():
        raise ValueError("Composed body lacks the current owner's exact effective public meanings")
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_owner_inputs import verify_native_producer

    planner_root = _Root(value.plan_proposal.root_id, roots[value.plan_proposal.root_id])
    origin_id = owner.provenance.native_origins.get(planner_root.root_id, planner_root.root_id) if owner.provenance else planner_root.root_id
    origin = planner_root if origin_id == planner_root.root_id else _Root(origin_id, roots[origin_id])
    planner = _completed_phase(planner_root, value.plan_proposal.path, origin=origin if origin is not planner_root else None)
    verify_native_producer(origin, planner)
    proposal = decode_plan_proposal(planner.artifact["payload"])
    origin, current = owner_question_maps(basis, owner)
    finalized = retained.current.prepared_plan if retained is not None else finalize_guide_plan(proposal, selection=owner.selection, depiction_key=value.depiction_key,
        library=library, offered_evidence_ids=phase_original_records(planner),
        required_account_keys=public.effective.history_account_keys, allowed_account_keys=public.effective.allowed_account_keys,
        mode=plan.mode, effective_public_obligations=public.effective, origin_questions=origin, current_questions=current,
        owner_inputs=owner, rank_drafting_context=planner.packet.get("provisional_rank_drafting"))
    if finalized != plan:
        raise ValueError("Composed plan does not reproduce from its checked public meanings and exact owner questions")
    assignment = build_writer_assignment(basis, owner.selection, owner.entries, owner.selection_proposal,
        plan_proposal=proposal, prepared_plan=plan,
        publication_scope=packet.get("publication_scope", {}),
        projection_version="v2", effective_public_obligations=public.effective)
    if any(packet.get(key) != expected for key, expected in assignment.packet().items()):
        raise ValueError("Composed body writer context differs from its actual accepted source and entry owners")


def make_composition_producer(
    run: Any, *, caption_assignment_path: str, prepared_caption_path: str, prepared_body_path: str,
    composition_receipt_path: str, assembled_draft_path: str,
    retained_caption: HostCompositionProducerV1 | None = None,
    retained_body: HostCompositionProducerV1 | None = None, owner: Any = None,
) -> HostCompositionProducerV1:
    """Bind saved components and their actual producers, plus the exact reader.

    Captures remain in the existing source store. The small reader inventory
    preserves the views in which original handles were issued so cold loading
    can use the ordinary original-restoration code, including inherited reads.
    """
    from pipeline.research.guide_body import PreparedBody
    from pipeline.research.guide_caption import PreparedCaption
    from pipeline.research.guide_owner_inputs import _current_root, owner_producer_binding

    root = _current_root(run)
    caption_ref = retained_caption.prepared_caption if retained_caption is not None else owner_producer_binding(run, prepared_caption_path)
    body_ref = retained_body.prepared_body if retained_body is not None else owner_producer_binding(run, prepared_body_path)
    roots = artifact_roots(run, owner)
    caption, body = read_model(caption_ref, roots, PreparedCaption), read_model(body_ref, roots, PreparedBody)
    views = {key: value.digest for key, value in getattr(run.library, "_retained_reader_views", {}).items()}
    from pipeline.research.capture_library import reader_view_digest

    manifest = run.library.manifest()
    candidates = {manifest["source_view_ref"]}
    if "source-view.json" in root.files:
        candidates.add(root.read("source-view.json", manifested=True)[0]["source_view_ref"])
    for path in root.files:
        if path.startswith("editorial/") and path.endswith(".json"):
            value = root.read(path, manifested=True)[0]
            if not isinstance(value, dict) or "header" not in value or "payload" not in value:
                continue
            for action in value.get("source_reads", []):
                receipt = root.read("sources/results/" + action["operation_id"] + ".json")[0]
                candidates.update((receipt["before_view"], receipt["after_view"]))
    for identity in candidates:
        view = run.library.store.get_view(identity)
        if set(view.capture_digests).issubset(run.library.source_view.capture_digests):
            selected = {key: manifest["bindings"][key] for key in view.capture_digests}
            views[reader_view_digest(identity, selected)] = identity
    snapshot = {"schema_version": "guide_composition_reader.v1", "reader": manifest, "retained_views": views}
    reader_path = f"editorial/{body.page_id}/composition-readers/{digest(snapshot)}.json"
    run.save(reader_path, snapshot)
    if caption.schema_version == "aag_web_component.v1":
        return HostCompositionProducerWeb(prepared_caption=caption_ref, prepared_body=body_ref,
            composition_receipt=owner_producer_binding(run, composition_receipt_path),
            assembled_draft=owner_producer_binding(run, assembled_draft_path),
            body_phase=(retained_body.body_phase if retained_body is not None
                else owner_producer_binding(run, body.producer.artifact_path)),
            source_reader=owner_producer_binding(run, reader_path))
    extra: dict[str, Any] = {}
    producer_model = HostCompositionProducerV1
    if caption.schema_version in {"prepared_aag_caption.v2", "prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
        from pipeline.research.guide_correction_inputs import _Root

        producer_model = HostCompositionProducerV2
        for field, origin in zip(("caption_source_phase", "caption_check_phase"), caption.package.origins, strict=True):
            origin_root = root if root.manifest["frozen"]["run_id"] == origin.run_id else (
                _Root(origin.run_id, roots[origin.run_id]) if origin.run_id in roots else None)
            if origin_root is None:
                raise ValueError("Composition is missing the caption's actual descriptive research root")
            extra[field] = origin_root.read(origin.artifact_path, manifested=True)[1]
    return producer_model(caption_assignment=(retained_caption.caption_assignment if retained_caption is not None
            else owner_producer_binding(run, caption_assignment_path)),
        prepared_caption=caption_ref, prepared_body=body_ref,
        composition_receipt=owner_producer_binding(run, composition_receipt_path),
        assembled_draft=owner_producer_binding(run, assembled_draft_path),
        caption_phase=(retained_caption.caption_phase if retained_caption is not None
            else owner_producer_binding(run, caption.producer.artifact_path)),
        body_phase=(retained_body.body_phase if retained_body is not None
            else owner_producer_binding(run, body.producer.artifact_path)),
        source_reader=owner_producer_binding(run, reader_path), **extra)


def save_record(run: Any, value: EditorialModel, *, category: str, page_id: str) -> GuideArtifactBinding:
    from pipeline.research.guide_owner_inputs import owner_producer_binding

    data = value.model_dump(mode="json")
    path = f"editorial/{page_id}/{category}/{digest(data)}.json"
    run.save(path, data)
    return owner_producer_binding(run, path)


def artifact_roots(run: Any, owner: Any = None) -> dict[str, Path]:
    from pipeline.research.guide_owner_inputs import _current_root

    current = _current_root(run)
    source = getattr(run, "owner_producer_root", current)
    from pipeline.research.archive_read_context import archive_identity_path

    roots = dict(getattr(run, "qualified_artifact_roots", {}))
    for key, value in {**dict(getattr(owner, "artifact_roots", {})),
            current.root_id: current.path, source.root_id: source.path}.items():
        if key in roots and archive_identity_path(roots[key]) != archive_identity_path(value):
            raise ValueError("Qualified execution artifact root conflicts with retained authority")
        roots[key] = value
    return roots


def current_progress(run: Any, page_id: str) -> GuidePageProgressV1:
    path = run.manifest.get("guide_page_progress", {}).get(page_id)
    if path is None:
        return GuidePageProgressV1(page_id=page_id, latest_stage="not_written")
    from pipeline.research.guide_owner_inputs import owner_producer_binding

    return read_model(owner_producer_binding(run, path), artifact_roots(run), GuidePageProgressV1)


def save_progress(run: Any, progress: GuidePageProgressV1) -> GuideArtifactBinding:
    reference = save_record(run, progress, category="output-progress", page_id=progress.page_id)
    run.manifest.setdefault("guide_page_progress", {})[progress.page_id] = reference.path
    # Flush the manifest index using the same immutable save protocol.
    run.save(reference.path, progress.model_dump(mode="json"))
    return reference


def record_partial_output(run: Any, *, page_id: str, paths: list[str]) -> None:
    """List files from this exact interrupted save, without qualifying a draft."""
    from pipeline.research.guide_owner_inputs import _current_root, owner_producer_binding

    progress = current_progress(run, page_id)
    current = _current_root(run)
    for path in paths:
        if path not in run.manifest["artifacts"]:
            continue
        if path.endswith(".md"):
            raw = (Path(run.directory) / path).read_bytes()
            reference = GuideArtifactBinding(root_id=current.root_id, path=path,
                raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=None)
        else:
            reference = owner_producer_binding(run, path)
        if reference not in progress.partial_artifacts:
            progress.partial_artifacts.append(reference)
    progress.latest_stage = "saving_manuscript"
    save_progress(run, progress)


def record_saved_output(run: Any, artifacts: Mapping[str, Any], *, page_id: str,
                        revision_key: str) -> GuideArtifactBinding:
    from pipeline.research.guide_owner_inputs import owner_producer_binding

    def bind(path: str) -> GuideArtifactBinding:
        if not path.endswith(".md"):
            return owner_producer_binding(run, path)
        raw = (Path(run.directory) / path).read_bytes()
        if run.manifest["artifacts"].get(path) != sha256(raw).hexdigest():
            raise ValueError("Saved formatted view is not manifested")
        from pipeline.research.guide_owner_inputs import _current_root

        return GuideArtifactBinding(root_id=_current_root(run).root_id, path=path,
            raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=None)
    value = SavedGuideOutputV1(page_id=page_id, revision_key=revision_key,
        prepared_draft=bind(artifacts["prepared_draft"]), page=bind(artifacts["page"]),
        page_sha256=artifacts["page_sha256"], views={key: GuideSavedViewV1(
            json_artifact=bind(row["json"]), formatted=bind(row["formatted"]), display_sha256=row["sha256"])
            for key, row in artifacts["views"].items()})
    reference = save_record(run, value, category="saved-outputs", page_id=page_id)
    progress = current_progress(run, page_id)
    if not any(row.saved == reference for row in progress.saved_outputs):
        progress.saved_outputs.append(GuideOutputReferenceV1(saved=reference))
    progress.latest_stage, progress.stage_error = "saved", None
    completed_paths = {value.page.path, value.prepared_draft.path,
                       *(path for view in value.views.values() for path in (view.json_artifact.path, view.formatted.path))}
    progress.partial_artifacts = [row for row in progress.partial_artifacts if row.path not in completed_paths]
    save_progress(run, progress)
    return reference


def native_producer(run: Any, phase: Any) -> NativeWholeDraftProducerV1:
    from pipeline.research.guide_delivery import original_delivery_receipt, phase_original_records
    from pipeline.research.guide_owner_inputs import owner_producer_binding

    if not isinstance(phase.artifact_path, str):
        raise ValueError("Authoring requires the actual completed phase artifact")
    return NativeWholeDraftProducerV1(phase=owner_producer_binding(run, phase.artifact_path),
        operation_id=phase.operation_id, payload_sha256=digest(phase.payload.model_dump(mode="json")),
        delivery_sha256=digest(original_delivery_receipt(phase_original_records(phase))))


def validate_saved_output(value: SavedGuideOutputV1, roots: Mapping[str, Path]) -> Any:
    from pipeline.addon.guide_v2 import format_guide, project_guide
    from pipeline.contracts.guide_v2 import ViewContext
    from pipeline.research.guide_authoring import PreparedDraft

    prepared = read_model(value.prepared_draft, roots, PreparedDraft)
    page = verify_artifact_binding(value.page, roots).value
    if (prepared.page.model_dump(mode="json") != page or prepared.page_sha256 != digest(page)
            or value.page_sha256 != prepared.page_sha256
            or page.get("zone_id", page.get("instance_id")) != value.page_id):
        raise ValueError("Saved manuscript page/prepared binding changed")
    for key, view in value.views.items():
        faction, disclosure = key.split("-")
        context = ViewContext.model_validate({"faction": {"alliance": "Alliance", "horde": "Horde", "unknown": "unknown"}[faction],
                                             "disclosure": disclosure})
        projected = project_guide(prepared.page, context)
        if verify_artifact_binding(view.json_artifact, roots).value != projected or digest(projected) != view.display_sha256:
            raise ValueError("Saved manuscript view binding changed")
        raw = verify_artifact_binding(view.formatted, roots)
        if raw.raw_size != len(format_guide(prepared.page, context).encode("utf-8")):
            raise ValueError("Saved manuscript formatted view changed")
        from pipeline.research.archive_read_context import archive_read_bytes

        actual = archive_read_bytes(Path(roots[view.formatted.root_id]) / view.formatted.path)
        if actual != format_guide(prepared.page, context).encode("utf-8"):
            raise ValueError("Saved manuscript formatted projection changed")
    return prepared


def validate_authoring_artifacts(value: GuideAuthoringArtifactsV1, roots: Mapping[str, Path], *,
                                 native_origins: Mapping[str, str] | None = None) -> Any:
    from pipeline.research.guide_authoring import (
        BoundAuthorProse,
        PreparedGuidePlan,
        _validate_bound,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import original_delivery_receipt, phase_original_records
    from pipeline.research.guide_owner_inputs import verify_native_producer

    saved = read_model(value.saved_output, roots, SavedGuideOutputV1)
    prepared = validate_saved_output(saved, roots)
    bound = read_model(value.bound_prose, roots, BoundAuthorProse)
    _validate_bound(bound)
    plan = read_model(value.prepared_plan, roots, PreparedGuidePlan)
    selection = verify_artifact_binding(value.selection, roots).value
    verify_artifact_binding(value.plan_proposal, roots)
    raw = verify_artifact_binding(value.draft, roots).value
    raw = raw.get("payload", raw)
    if (value.page_id != saved.page_id or value.revision_key != saved.revision_key
            or plan.plan.page_id != value.page_id or plan.plan.depiction_key != value.depiction_key
            or prepared.bound_prose_sha256 != bound.bound_prose_sha256 or raw != bound.draft.model_dump(mode="json")
            or bound.original_draft_sha256 != digest(raw) or prepared.draft_sha256 != digest(raw)
            or prepared.selection_sha256 != digest(selection) or bound.selection_sha256 != digest(selection)
            or prepared.plan_sha256 != plan.plan_sha256 or bound.plan_sha256 != plan.plan_sha256
            or value.link_state != ("pending" if prepared.status == "links_pending" else "compiled")):
        raise ValueError("Authoring record differs from its exact manuscript inputs")
    producer = value.producer
    if isinstance(producer, (HostCompositionProducerV1, HostCompositionProducerWeb)):
        if not isinstance(value, GuideAuthoringArtifactsV2):
            raise ValueError("Host composition requires its explicit V2 authoring inventory")
        validate_composition_producer(value, roots, bound=bound, plan=plan, native_origins=native_origins)
    elif isinstance(producer, NativeWholeDraftProducerV1):
        if value.draft != producer.phase:
            raise ValueError("Native manuscript must bind its actual whole-draft phase")
        root = _Root(producer.phase.root_id, roots[producer.phase.root_id])
        origin_id = (native_origins or {}).get(root.root_id, root.root_id)
        origin = _Root(origin_id, roots[origin_id]) if origin_id != root.root_id else root
        phase = _completed_phase(root, producer.phase.path, origin=origin if origin is not root else None)
        verify_native_producer(origin, phase)
        header = phase.artifact["header"]
        if (header["subject_id"] != value.page_id or header["schema_version"] != "AuthorDraft.v1"
                or header["model_operation_id"] != producer.operation_id
                or digest(phase.artifact["payload"]) != producer.payload_sha256
                or digest(original_delivery_receipt(phase_original_records(phase))) != producer.delivery_sha256):
            raise ValueError("Authoring native producer identity or delivery changed")
    else:
        from pipeline.research.guide_correction_authoring import (
            GuideCorrectionAuthoringReceipt,
            GuideCorrectionAuthoringReceiptV2,
            GuideCorrectionAuthoringReceiptV3,
            parse_correction_authoring_receipt,
            resolve_historical_correction_receipt,
            verified_targeted_receipt,
        )

        operation = parse_correction_authoring_receipt(verify_artifact_binding(producer.receipt, roots).value)
        historical_inventory = None
        if isinstance(operation, GuideCorrectionAuthoringReceiptV3):
            historical_inventory = resolve_historical_correction_receipt(operation, roots=roots)
            if (producer.predecessors != [operation.predecessor] or value.predecessor != operation.predecessor
                    or value.derivation_receipt != producer.receipt):
                raise ValueError("Historical authoring envelope changed its OLD predecessor")
            operation = historical_inventory.operation
        if producer.derivation == "targeted_assembly":
            if not isinstance(operation, GuideCorrectionAuthoringReceiptV2):
                raise ValueError("Targeted host producer requires its exact V2 operation receipt")
            targeted_receipt = operation
            verified_targeted_receipt(targeted_receipt, roots=roots, page_id=value.page_id, native_origins=native_origins,
                                      historical_inventory=historical_inventory)
            if (len(producer.predecessors) != 1 or producer.predecessors[0] != targeted_receipt.predecessor
                    or value.predecessor != targeted_receipt.predecessor or value.derivation_receipt != producer.receipt
                    or value.effective_links != targeted_receipt.effective_link_derivation
                    or value.selection != targeted_receipt.selection or value.plan_proposal != targeted_receipt.plan_proposal
                    or value.prepared_plan != targeted_receipt.prepared_plan
                    or targeted_receipt.successor_draft_sha256 != digest(raw)
                    or targeted_receipt.successor_bound_prose_sha256 != bound.bound_prose_sha256
                    or targeted_receipt.successor_selection_sha256 != prepared.selection_sha256
                    or targeted_receipt.successor_plan_sha256 != prepared.plan_sha256
                    or targeted_receipt.prepared_draft_sha256 != digest(prepared.model_dump(mode="json"))
                    or targeted_receipt.page_sha256 != prepared.page_sha256):
                raise ValueError("Targeted authoring record differs from its exact host receipt/output")
            return prepared
        if producer.derivation == "cast_role_projection":
            from pipeline.research.guide_authoring import GuideSelection
            from pipeline.research.guide_cast_role_return import (
                CastRoleAuthoringReceipt,
                project_cast_role_page,
            )
            if (not isinstance(operation, CastRoleAuthoringReceipt) or len(producer.predecessors) != 1
                    or value.predecessor != producer.predecessors[0] or value.derivation_receipt != producer.receipt):
                raise ValueError("Cast-role authoring requires its exact projection receipt and predecessor")
            parent = verify_artifact_binding(producer.predecessors[0], roots).value
            parent_bound = read_model(GuideArtifactBinding.model_validate(parent["bound_prose"]), roots, BoundAuthorProse)
            if historical_inventory is not None:
                parent_bound = historical_inventory.working_bound
            parent_selection = read_model(GuideArtifactBinding.model_validate(parent["owner"]["producers"]["selection"]), roots, GuideSelection)
            prior_authoring = read_model(GuideArtifactBinding.model_validate(parent["authoring_output"]), roots, GuideAuthoringArtifactsV1)
            if operation.retained_caption != authoring_caption_binding(prior_authoring, roots):
                raise ValueError("Cast-role projection changed the accepted caption component")
            if operation.retained_caption is not None:
                verify_artifact_binding(operation.retained_caption, roots)
            current_selection = GuideSelection.model_validate(selection)
            projected = project_cast_role_page(parent_bound.draft.page, parent_selection, current_selection, operation.actor_ids)
            expected = parent_bound.draft.model_copy(update={"page": projected})
            if (bound.draft != expected or operation.original_draft_payload_sha256 != parent_bound.original_draft_sha256
                    or operation.original_bound_prose_sha256 != parent_bound.bound_prose_sha256
                    or operation.successor_bound_prose_sha256 != bound.bound_prose_sha256
                    or operation.successor_plan_sha256 != plan.plan_sha256
                    or operation.successor_selection_sha256 != prepared.selection_sha256):
                raise ValueError("Cast-role host projection changed protected manuscript content")
            verify_artifact_binding(operation.authority, roots)
            if value.effective_links is not None:
                verify_artifact_binding(value.effective_links, roots)
            return prepared
        if producer.derivation != "binding_only":
            raise ValueError("Unsupported authoring host derivation: " + producer.derivation)
        if not isinstance(operation, GuideCorrectionAuthoringReceipt):
            raise ValueError("Binding-only host producer requires its exact V1 operation receipt")
        receipt = operation
        if (len(producer.predecessors) != 1 or value.predecessor != producer.predecessors[0]
                or value.derivation_receipt != producer.receipt):
            raise ValueError("Binding-only producer changed its exact predecessor or receipt")
        predecessor = verify_artifact_binding(producer.predecessors[0], roots).value
        if predecessor.get("schema_version") not in {
                "guide_protected_authoring.v1", "guide_protected_authoring.v2", "guide_authoring_artifacts.v1"}:
            raise ValueError("Binding-only producer requires a declared predecessor format")
        parent_bound = read_model(GuideArtifactBinding.model_validate(predecessor["bound_prose"]), roots, BoundAuthorProse)
        if historical_inventory is not None:
            parent_bound = historical_inventory.working_bound
        _validate_bound(parent_bound)
        parent_plan = read_model(GuideArtifactBinding.model_validate(predecessor["prepared_plan"]), roots, PreparedGuidePlan)
        proposal_value = verify_artifact_binding(value.plan_proposal, roots).value
        if (receipt.original_draft_payload_sha256 != parent_bound.original_draft_sha256
                or receipt.original_bound_prose_sha256 != parent_bound.bound_prose_sha256
                or receipt.original_plan_sha256 != parent_plan.plan_sha256
                or receipt.original_selection_sha256 != parent_bound.selection_sha256
                or receipt.retained_plan_proposal_sha256 != digest(proposal_value.get("payload", proposal_value))):
            raise ValueError("Binding-only receipt changed its explicit predecessor inputs")
        if (not receipt.binding_only_revalidation or receipt.original_draft_payload_sha256 != digest(raw)
                or receipt.successor_bound_prose_sha256 != bound.bound_prose_sha256
                or receipt.successor_selection_sha256 != prepared.selection_sha256
                or receipt.successor_plan_sha256 != prepared.plan_sha256):
            raise ValueError("Binding-only authoring receipt changed")
        for predecessor in producer.predecessors:
            verify_artifact_binding(predecessor, roots)
    if value.effective_links is not None:
        verify_artifact_binding(value.effective_links, roots)
    return prepared


def validate_composition_producer(value: GuideAuthoringArtifactsV2, roots: Mapping[str, Path], *,
                                  bound: Any, plan: Any, native_origins: Mapping[str, str] | None = None) -> None:
    """Rebuild the exact host assembly after authenticating both actual writers."""
    if isinstance(value.producer, HostCompositionProducerWeb):
        return _validate_web_composition_producer(value, roots, bound=bound, plan=plan,
            native_origins=native_origins)
    from types import SimpleNamespace

    from pipeline.research.capture_library import CaptureLibrary, reader_view_digest
    from pipeline.research.guide_authoring import GuideSelection
    from pipeline.research.guide_body import (
        GuideCompositionReceipt,
        GuideCompositionReceiptV2,
        PreparedBody,
        assemble_guide,
        finalize_body,
    )
    from pipeline.research.guide_caption import (
        CaptionAssignment,
        PreparedCaption,
        caption_packet_view,
        finalize_caption,
        qualify_caption_return_composition,
        validate_caption_producer,
    )
    from pipeline.research.guide_correction_inputs import (
        _completed_phase,
        _ConfinedCaptureStore,
        _restore_records,
        _Root,
    )
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_owner_inputs import verify_native_producer

    producer = value.producer
    for ref in composition_bindings(producer):
        verify_artifact_binding(ref, roots)
    if value.draft != producer.assembled_draft:
        raise ValueError("Host composition draft must name its actual assembled artifact")
    raw = verify_artifact_binding(producer.assembled_draft, roots).value
    if raw.get("schema_version") != "guide_host_composed_draft.v1" or "header" in raw:
        raise ValueError("A host-composed draft cannot masquerade as a native whole-draft phase")
    assignment = read_model(producer.caption_assignment, roots, CaptionAssignment)
    caption = read_model(producer.prepared_caption, roots, PreparedCaption)
    body = read_model(producer.prepared_body, roots, PreparedBody)
    raw_receipt = verify_artifact_binding(producer.composition_receipt, roots).value
    receipt = (GuideCompositionReceiptV2 if raw_receipt.get("schema_version") == "guide_author_composition.v2"
        else GuideCompositionReceipt).model_validate(raw_receipt)
    phases = []
    for ref, component, schema in ((producer.caption_phase, caption, "CaptionResult.v1"),
                                   (producer.body_phase, body, "GuideBodyDraft.v1")):
        root = _Root(ref.root_id, roots[ref.root_id])
        if root.read(ref.path, manifested=True)[1] != ref or ref.path != component.producer.artifact_path:
            raise ValueError("Composition component lacks its exact manifested native producer")
        origin_id = (native_origins or {}).get(root.root_id, root.root_id)
        origin = root if origin_id == root.root_id else _Root(origin_id, roots[origin_id])
        phase = _completed_phase(root, ref.path, origin=origin if origin is not root else None)
        verify_native_producer(origin, phase)
        header = phase.artifact["header"]
        if (header.get("schema_version") != schema or header.get("subject_id") != value.page_id
                or header.get("model_operation_id") != component.producer.operation_id
                or header.get("input_hashes", {}).get("packet") != component.producer.phase_input_sha256
                or phase.artifact["payload"] != component.result.model_dump(mode="json")):
            raise ValueError("Composition native producer identity, input or output changed")
        phases.append(phase)
    if producer.caption_phase == producer.body_phase:
        raise ValueError("Composition requires separate actual caption and body producers")
    descriptive_caption = caption.schema_version in {"prepared_aag_caption.v2", "prepared_aag_caption.v3", "prepared_aag_caption.v4"}
    if descriptive_caption != isinstance(producer, HostCompositionProducerV2):
        raise ValueError("Composition caption format differs from its explicit native research recipe")
    if not descriptive_caption:
        validate_caption_producer(caption, phases[0].artifact)
    snapshot = verify_artifact_binding(producer.source_reader, roots).value
    if snapshot.get("schema_version") != "guide_composition_reader.v1":
        raise ValueError("Composition source reader has an unknown contract")
    reader = snapshot["reader"]
    store = _ConfinedCaptureStore(Path(roots[producer.source_reader.root_id]) / "sources/objects")
    view = store.get_view(reader["source_view_ref"])
    library = CaptureLibrary(store, view, bindings=reader["bindings"])
    if library.manifest() != reader:
        raise ValueError("Composition source reader differs from its exact source view")
    retained = {}
    for key, identity in snapshot["retained_views"].items():
        prior_view = store.get_view(identity)
        selected = {capture: reader["bindings"][capture] for capture in prior_view.capture_digests}
        if key != reader_view_digest(identity, selected):
            raise ValueError("Composition retained reader identity changed")
        retained[key] = prior_view
    library._retained_reader_views = retained
    if descriptive_caption:
        from pipeline.research.guide_aag_caption import authenticate_aag_caption
        from pipeline.research.guide_aag_contracts import validate_aag_brief

        _restore_records(library, caption.package.source_records)
        # Reissue exact crops from their authenticated parents before restoring
        # the writer's deliberately metadata-free delivery records.
        validate_aag_brief(assignment, package=caption.package, library=library)
        _restore_records(library, list(phase_original_records(phases[0]).values()))
        _restore_records(library, list(phase_original_records(phases[1]).values()))
        caption_root = _Root(producer.caption_phase.root_id, roots[producer.caption_phase.root_id])
        origin_id = (native_origins or {}).get(caption_root.root_id, caption_root.root_id)
        origin = caption_root if origin_id == caption_root.root_id else _Root(origin_id, roots[origin_id])
        source_ref, check_ref = producer.caption_source_phase, producer.caption_check_phase
        if source_ref.root_id != check_ref.root_id:
            raise ValueError("Caption descriptive research requires its actual paired source/check root")
        research_root = _Root(source_ref.root_id, roots[source_ref.root_id])
        expected = [(o.run_id, o.artifact_path) for o in caption.package.origins]
        if expected != [(research_root.manifest["frozen"]["run_id"], source_ref.path),
                        (research_root.manifest["frozen"]["run_id"], check_ref.path)]:
            raise ValueError("Composition changed its caption's native descriptive research bindings")
        authenticate_aag_caption(caption, root=origin, research_root=research_root, library=library)
        checked_opening = caption.package.frame["checked_opening"]
        checked_boundary_sha256 = caption.package.frame["checked_boundary_sha256"]
    else:
        originals = merge_original_records(*(phase_original_records(phase) for phase in phases))
        _restore_records(library, list(originals.values()))
        checked_opening = assignment.checked_opening.model_dump(mode="json")
        checked_boundary_sha256 = assignment.checked_boundary_sha256
    selection = read_model(value.selection, roots, GuideSelection)
    if getattr(plan, "schema_version", None) == "prepared_guide_plan.v2" and phases[1].packet.get("retained_authoring_context") is None:
        from pipeline.research.guide_public_selection import PublicSelectionAssignment
        from pipeline.research.guide_public_selection_io import (
            PublicSelectionProducerReceipt,
            qualify_public_selection_assignment,
        )

        public_receipt = PublicSelectionProducerReceipt.model_validate(phases[1].packet.get("public_selection_producers"))
        public_assignment = read_model(public_receipt.assignment, roots, PublicSelectionAssignment)
        for reference in (public_receipt.proposal, public_receipt.assessment):
            root = _Root(reference.root_id, roots[reference.root_id])
            origin_id = (native_origins or {}).get(root.root_id, root.root_id)
            origin = root if origin_id == root.root_id else _Root(origin_id, roots[origin_id])
            phase = _completed_phase(root, reference.path, origin=origin if origin is not root else None)
            verify_native_producer(origin, phase)
            _restore_records(library, list(phase_original_records(phase).values()))
        public = qualify_public_selection_assignment(public_receipt, assignment=public_assignment,
            library=library, roots=roots, native_origins=native_origins)
        public.validate(require_owner=False)
        context = phases[1].packet.get("writer_context", {})
        if (plan.effective_public_selection_sha256 != public.effective.selection_sha256
                or context.get("schema_version") != "guide_writer_context.v2"
                or context.get("effective_public_obligations") != public.effective.packet()
                or phases[1].packet.get("brief") != public.effective.public_brief.model_dump(mode="json")
                or phases[1].packet.get("independent_boundary") != public.effective.public_boundary.model_dump(mode="json")
                or public_assignment.original_brief.depiction.model_dump(mode="json") != checked_opening
                or digest(public_assignment.original_boundary.model_dump(mode="json")) != checked_boundary_sha256):
            raise ValueError("Composed body changed its accepted public selection or original checked source frame")

    def actual(phase: Any, component: Any) -> Any:
        return SimpleNamespace(payload=component.result, actual_originals=phase_original_records(phase),
            history=list(phase.delivered_history), operation_id=phase.artifact["header"]["model_operation_id"],
            artifact_path=phase.path)

    if not descriptive_caption:
        view = (caption_packet_view(phases[0].packet, assignment=assignment, library=library)
            if "caption_packet_view" in phases[0].packet else None)
        if finalize_caption(actual(phases[0], caption), assignment=assignment, library=library, packet_view=view) != caption:
            raise ValueError("Caption component does not reproduce from its actual native delivery")
    if finalize_body(actual(phases[1], body), selection=selection, plan=plan, library=library,
                     lore_targets=body.lore_targets) != body:
        raise ValueError("Body component does not reproduce from its actual native delivery")
    caption_return = (qualify_caption_return_composition(receipt.caption_return, current_authoring=value,
        roots=roots, library=library, native_origins=native_origins)
        if isinstance(receipt, GuideCompositionReceiptV2) else None)
    from pipeline.research.guide_retained_authoring import composition_retained_options
    retained_options = composition_retained_options(phases[1].packet, roots=roots, library=library)
    if retained_options:
        context = retained_options["retained_context"]
        context.validate_current(context.current.owner_inputs, selection, plan)
        effective = context.effective
        if (phases[1].packet.get("writer_context", {}).get("effective_public_obligations") != effective.packet()
                or plan.effective_public_selection_sha256 != effective.selection_sha256):
            raise ValueError("Retained composition changed its accepted plan meanings")
    rebuilt, recomposed = assemble_guide(body, caption, assignment=assignment, selection=selection, plan=plan,
        library=library, lore_targets=bound.lore_targets, source_packet=bound.source_packet, **retained_options,
        **({"caption_return": caption_return, "caption_return_binding": receipt.caption_return}
            if caption_return is not None else {}))
    if rebuilt != bound or recomposed != receipt or raw["payload"] != rebuilt.draft.model_dump(mode="json"):
        raise ValueError("Host composition differs from its exact component outputs, ownership or field proof")
    _validate_composition_tail(value, roots, bound=bound, plan=plan, selection=selection,
        producer=producer, body_phase=phases[1], rebuilt=rebuilt, library=library,
        native_origins=native_origins, caption_return=caption_return)


def _validate_web_composition_producer(value: GuideAuthoringArtifactsV2, roots: Mapping[str, Path], *,
        bound: Any, plan: Any, native_origins: Mapping[str, str] | None = None) -> None:
    """Authenticate fresh web work and the unchanged body without a legacy phase."""
    from types import SimpleNamespace

    from pipeline.aag.guide_adapter import AagWebComponent, validate_web_component
    from pipeline.research.capture_library import CaptureLibrary, reader_view_digest
    from pipeline.research.guide_authoring import GuideSelection
    from pipeline.research.guide_body import (
        GuideCompositionReceiptWeb,
        PreparedBody,
        assemble_guide,
        finalize_body,
    )
    from pipeline.research.guide_correction_inputs import (
        _completed_phase,
        _ConfinedCaptureStore,
        _restore_records,
        _Root,
    )
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_owner_inputs import verify_native_producer

    producer = value.producer
    for reference in composition_bindings(producer):
        verify_artifact_binding(reference, roots)
    if value.draft != producer.assembled_draft:
        raise ValueError("Fresh composition must name its actual host-assembled draft")
    raw = verify_artifact_binding(producer.assembled_draft, roots).value
    if raw.get("schema_version") != "guide_host_composed_draft.v1" or "header" in raw:
        raise ValueError("Fresh host composition cannot masquerade as a native whole draft")
    caption = read_model(producer.prepared_caption, roots, AagWebComponent)
    validate_web_component(caption, root=Path(roots[producer.prepared_caption.root_id]))
    body = read_model(producer.prepared_body, roots, PreparedBody)
    receipt = read_model(producer.composition_receipt, roots, GuideCompositionReceiptWeb)
    reference = producer.body_phase
    root = _Root(reference.root_id, roots[reference.root_id])
    if reference.path != body.producer.artifact_path or root.read(reference.path, manifested=True)[1] != reference:
        raise ValueError("Fresh composition lacks its exact body producer")
    origin_id = (native_origins or {}).get(root.root_id, root.root_id)
    origin = root if origin_id == root.root_id else _Root(origin_id, roots[origin_id])
    phase = _completed_phase(root, reference.path, origin=origin if origin is not root else None)
    verify_native_producer(origin, phase)
    header = phase.artifact["header"]
    if (header.get("schema_version") != "GuideBodyDraft.v1"
            or header.get("subject_id") != value.page_id
            or header.get("model_operation_id") != body.producer.operation_id
            or header.get("input_hashes", {}).get("packet") != body.producer.phase_input_sha256
            or phase.artifact["payload"] != body.result.model_dump(mode="json")):
        raise ValueError("Fresh composition body native input/output identity changed")
    snapshot = verify_artifact_binding(producer.source_reader, roots).value
    if snapshot.get("schema_version") != "guide_composition_reader.v1":
        raise ValueError("Fresh composition source reader has an unknown contract")
    reader = snapshot["reader"]
    store = _ConfinedCaptureStore(Path(roots[producer.source_reader.root_id]) / "sources/objects")
    view = store.get_view(reader["source_view_ref"])
    library = CaptureLibrary(store, view, bindings=reader["bindings"])
    if library.manifest() != reader:
        raise ValueError("Fresh composition body reader changed")
    retained = {}
    for key, identity in snapshot["retained_views"].items():
        prior = store.get_view(identity)
        selected = {capture: reader["bindings"][capture] for capture in prior.capture_digests}
        if key != reader_view_digest(identity, selected):
            raise ValueError("Fresh composition retained body source identity changed")
        retained[key] = prior
    library._retained_reader_views = retained
    _restore_records(library, list(phase_original_records(phase).values()))
    selection = read_model(value.selection, roots, GuideSelection)
    if getattr(plan, "schema_version", None) == "prepared_guide_plan.v2" and phase.packet.get("retained_authoring_context") is None:
        from pipeline.research.guide_public_selection import PublicSelectionAssignment
        from pipeline.research.guide_public_selection_io import (
            PublicSelectionProducerReceipt,
            qualify_public_selection_assignment,
        )

        public_receipt = PublicSelectionProducerReceipt.model_validate(phase.packet.get("public_selection_producers"))
        public_assignment = read_model(public_receipt.assignment, roots, PublicSelectionAssignment)
        for reference in (public_receipt.proposal, public_receipt.assessment):
            checked_root = _Root(reference.root_id, roots[reference.root_id])
            original_id = (native_origins or {}).get(checked_root.root_id, checked_root.root_id)
            original = checked_root if original_id == checked_root.root_id else _Root(original_id, roots[original_id])
            checked = _completed_phase(checked_root, reference.path,
                origin=original if original is not checked_root else None)
            verify_native_producer(original, checked)
            _restore_records(library, list(phase_original_records(checked).values()))
        public = qualify_public_selection_assignment(public_receipt, assignment=public_assignment,
            library=library, roots=roots, native_origins=native_origins)
        public.validate(require_owner=False)
        context = phase.packet.get("writer_context", {})
        if (plan.effective_public_selection_sha256 != public.effective.selection_sha256
                or context.get("schema_version") != "guide_writer_context.v2"
                or context.get("effective_public_obligations") != public.effective.packet()
                or phase.packet.get("brief") != public.effective.public_brief.model_dump(mode="json")
                or phase.packet.get("independent_boundary") != public.effective.public_boundary.model_dump(mode="json")
                or public_assignment.original_brief.depiction.model_dump(mode="json") != caption.assignment.checked_opening
                or digest(public_assignment.original_boundary.model_dump(mode="json")) != caption.assignment.checked_boundary_sha256):
            raise ValueError("Fresh composition body changed its accepted public selection or checked frame")
    actual = SimpleNamespace(payload=body.result, actual_originals=phase_original_records(phase),
        history=list(phase.delivered_history), operation_id=phase.artifact["header"]["model_operation_id"],
        artifact_path=phase.path)
    if finalize_body(actual, selection=selection, plan=plan, library=library, lore_targets=body.lore_targets) != body:
        raise ValueError("Fresh composition body does not reproduce from its native delivery")
    from pipeline.research.guide_retained_authoring import composition_retained_options
    retained_options = composition_retained_options(phase.packet, roots=roots, library=library)
    if retained_options:
        context = retained_options["retained_context"]
        context.validate_current(context.current.owner_inputs, selection, plan)
        effective = context.effective
        if (phase.packet.get("writer_context", {}).get("effective_public_obligations") != effective.packet()
                or plan.effective_public_selection_sha256 != effective.selection_sha256):
            raise ValueError("Retained composition changed its accepted plan meanings")
    rebuilt, recomposed = assemble_guide(body, caption, assignment=caption.assignment,
        selection=selection, plan=plan, library=library, lore_targets=bound.lore_targets,
        source_packet=bound.source_packet, **retained_options)
    if rebuilt != bound or recomposed != receipt or raw["payload"] != rebuilt.draft.model_dump(mode="json"):
        raise ValueError("Fresh composition changed its exact components, field ownership or proof")
    _validate_composition_tail(value, roots, bound=bound, plan=plan, selection=selection,
        producer=producer, body_phase=phase, rebuilt=rebuilt, library=library, native_origins=native_origins)


def _validate_composition_tail(value: GuideAuthoringArtifactsV2, roots: Mapping[str, Path], *,
        bound: Any, plan: Any, selection: Any, producer: Any, body_phase: Any,
        rebuilt: Any, library: Any, native_origins: Mapping[str, str] | None = None,
        caption_return: Any = None) -> None:
    from pipeline.research.guide_authoring import finalize_bound_links
    from pipeline.research.guide_caption import (
        validate_caption_return_display,
        validate_caption_return_links,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_owner_inputs import verify_native_producer
    marker = body_phase.packet.get("prose_revision")
    if marker is not None:
        from pipeline.research.guide_authoring import BoundAuthorProse, validate_prose_revision
        from pipeline.research.guide_correction_contracts import (
            GuideProseCorrectionRequestV6,
            parse_correction_request_json,
        )
        from pipeline.research.guide_prose_repair import (
            prose_revision_fields,
            prose_revision_findings,
        )
        from pipeline.research.guide_review import GuideSourceReview
        from pipeline.research.guide_workflow import validate_history_revision_links

        request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(
            GuideArtifactBinding.model_validate(marker["request"]), roots).value))
        from pipeline.research.guide_owner_prose import (
            load_owner_prose_request,
            owner_prose_component_source,
            owner_prose_scope,
            owner_prose_writer_packet,
        )

        selected_scope = owner_prose_scope(request)
        owner_requested = selected_scope is not None
        if selected_scope is None and isinstance(request, GuideProseCorrectionRequestV6):
            selected_scope = request.prose_scope
        if (selected_scope is None or marker != {
                "schema_version": "guide_owner_prose_revision.v1" if owner_requested else "guide_prose_revision.v1",
                "request": marker["request"], "scope": selected_scope.model_dump(mode="json")}):
            raise ValueError("Prose component revision changed its typed request scope")
        prior = read_model(selected_scope.authoring, roots,
            GuideAuthoringArtifactsV1 if owner_requested else GuideAuthoringArtifactsV2)
        previous = validate_authoring_artifacts(prior, roots, native_origins=native_origins)
        previous_bound = read_model(prior.bound_prose, roots, BoundAuthorProse)
        component_source = owner_prose_component_source(prior, roots) if owner_requested else prior
        if (request.parent_page_sha256 != previous.page_sha256 or prior.prepared_plan != value.prepared_plan
                or prior.plan_proposal != value.plan_proposal
                or verify_artifact_binding(prior.selection, roots).value != selection.model_dump(mode="json")
                or any(getattr(component_source.producer, name) != getattr(producer, name)
                    for name in ("caption_assignment", "prepared_caption", "caption_phase"))):
            raise ValueError("Prose component revision changed its retained page, plan, selection or caption")
        if owner_requested:
            if (selected_scope.prepared_plan != prior.prepared_plan
                    or selected_scope.prepared_body != component_source.producer.prepared_body):
                raise ValueError("Owner prose revision changed its retained plan or body")
            from pipeline.research.guide_delivery import phase_original_records

            owner_record = load_owner_prose_request(selected_scope, roots=roots,
                prior_draft=previous_bound.draft, prepared_draft=previous, library=library,
                offered_evidence_ids=phase_original_records(body_phase))
            fields = owner_record.body_fields
            if (body_phase.packet.get("owner_prose_requests") != owner_prose_writer_packet(owner_record)
                    or "prose_review_findings" in body_phase.packet):
                raise ValueError("Owner prose revision changed its explicit request or invented a source verdict")
        else:
            reviewed = verify_artifact_binding(selected_scope.review, roots).value
            material = [row for row in GuideSourceReview.model_validate(reviewed["source_review"]).findings
                if row.severity == "material" and row.requested_action == "rewrite"]
            findings, _, gaps = prose_revision_findings(draft=previous_bound.draft, plan=plan,
                prepared_draft=previous, findings=material, reader_reviews=(), review_views=())
            fields = prose_revision_fields(draft=previous_bound.draft, plan=plan, prepared_draft=previous,
                findings=findings, reader_reviews=(), review_views=())
            if (gaps or fields != frozenset(selected_scope.body_fields)
                    or set(selected_scope.finding_keys) != {row.key for row in findings}):
                raise ValueError("Prose component revision differs from its material reviewed fields")
            if (body_phase.packet.get("prose_review_findings") != [row.model_dump(mode="json") for row in findings]
                    or "owner_prose_requests" in body_phase.packet):
                raise ValueError("Prose component revision changed its actual source review feedback")
        validate_prose_revision(bound, prior_draft=previous_bound.draft, allowed_fields=fields)
        links = previous.link_assembly.assembled_proposals if previous.link_assembly is not None else []
        expected_prior = previous_bound.draft.model_copy(deep=True)
        expected_prior.lore_links = list(links)
        if (body_phase.packet.get("allowed_prose_fields") != sorted(fields)
                or body_phase.packet.get("prior_manuscript") != expected_prior.model_dump(mode="json")):
            raise ValueError("Prose component revision changed its actual prior manuscript or review feedback")
        validate_history_revision_links(bound.draft, prior=previous_bound.draft, allowed_fields=fields, effective_links=links)
    if value.link_state == "compiled":
        effective = rebuilt.draft.lore_links
        if value.effective_links is not None:
            from pipeline.research.guide_authoring import LinkRepairPayload

            reference = value.effective_links
            root = _Root(reference.root_id, roots[reference.root_id])
            origin_id = (native_origins or {}).get(root.root_id, root.root_id)
            origin = root if origin_id == root.root_id else _Root(origin_id, roots[origin_id])
            phase = _completed_phase(root, reference.path, origin=origin if origin is not root else None)
            verify_native_producer(origin, phase)
            repair = LinkRepairPayload.model_validate(phase.artifact["payload"])
            if repair.bound_prose_sha256 != rebuilt.bound_prose_sha256:
                raise ValueError("Composition link repair belongs to another manuscript")
            effective = repair.lore_links
        saved = read_model(value.saved_output, roots, SavedGuideOutputV1)
        prepared = finalize_bound_links(rebuilt, effective, library=library)
        if caption_return is not None:
            validate_caption_return_links(effective, caption_return)
            validate_caption_return_display(prepared, caption_return)
        if prepared != validate_saved_output(saved, roots):
            raise ValueError("Composed manuscript links differ from their exact accepted proposals")


@historical_verification_operation
def qualify_output(run: Any, value: GuideAuthoringArtifactsV1, *, owner: Any) -> GuideArtifactBinding:
    exclude_current_output(Path(run.directory))
    validate_authoring_artifacts(value, artifact_roots(run, owner),
        native_origins=getattr(getattr(owner, "provenance", None), "native_origins", {}))
    if isinstance(value, GuideAuthoringArtifactsV2):
        from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

        basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
            library=owner.library, offered_evidence_ids=owner.authorized_original_ids,
            entries=owner.entries, selection=owner.selection)
        validate_composition_owner(value, artifact_roots(run, owner), owner=owner, basis=basis, library=owner.library)
    reference = save_record(run, value, category="authoring-outputs", page_id=value.page_id)
    progress = current_progress(run, value.page_id)
    for row in progress.saved_outputs:
        if row.saved == value.saved_output:
            row.authoring = reference
            break
    else:
        raise ValueError("Qualified authoring output has no saved candidate")
    progress.latest_stage, progress.stage_error = "authoring_qualified", None
    save_progress(run, progress)
    return reference


def record_review(run: Any, *, authoring: GuideArtifactBinding | None, review_path: str, page_id: str,
                  owner: Any = None, saved_output: GuideArtifactBinding | None = None) -> GuideArtifactBinding:
    from pipeline.research.guide_owner_inputs import owner_producer_binding

    roots = artifact_roots(run, owner)
    authored = read_model(authoring, roots, GuideAuthoringArtifactsV1) if authoring is not None else None
    if authored is not None:
        if authored.page_id != page_id or saved_output is not None and saved_output != authored.saved_output:
            raise ValueError("Review subject differs from its authoring output")
        saved_output = authored.saved_output
    if saved_output is None:
        raise ValueError("Review requires its exact saved output")
    saved = read_model(saved_output, roots, SavedGuideOutputV1)
    if saved.page_id != page_id:
        raise ValueError("Review subject differs from its saved output")
    review_ref = owner_producer_binding(run, review_path)
    review = verify_artifact_binding(review_ref, roots).value
    prepared = validate_saved_output(saved, roots)
    if any(review.get(key) != expected for key, expected in {
            "page_sha256": prepared.page_sha256, "selection_sha256": prepared.selection_sha256,
            "plan_sha256": prepared.plan_sha256}.items()):
        raise ValueError("Review belongs to another exact manuscript")
    if {view["key"].removeprefix("view-"): view["display_sha256"] for view in review["views"]} != {
            key: row.display_sha256 for key, row in saved.views.items()}:
        raise ValueError("Review belongs to another set of displayed views")
    phase_refs = [owner_producer_binding(run, path) for path in review["phase_paths"]]
    if len(phase_refs) != 7 or len(review["reader_reviews"]) != 6:
        raise ValueError("A completed review requires source and all six reader checks")
    source = verify_artifact_binding(phase_refs[0], roots).value
    packet = json.loads(source["history"][0]["content"])
    audit_path = packet.get("source_review_metadata_audit", {}).get("artifact_path")
    value = GuideReviewArtifactsV1(authoring=authoring, saved_output=saved_output, review_result=review_ref, source_review=phase_refs[0],
        reader_reviews=phase_refs[1:], metadata_audit=owner_producer_binding(run, audit_path) if audit_path else None,
        page_sha256=prepared.page_sha256, selection_sha256=prepared.selection_sha256,
        plan_sha256=prepared.plan_sha256, view_sha256={key: row.display_sha256 for key, row in saved.views.items()})
    reference = save_record(run, value, category="reviewed-outputs", page_id=page_id)
    progress = current_progress(run, page_id)
    progress.selected_output = GuideOutputReferenceV1(saved=saved_output, authoring=authoring)
    progress.completed_review = reference
    progress.latest_stage, progress.stage_error = "review_completed", None
    save_progress(run, progress)
    return reference


def progress_row(run: Any, page_id: str, row: Mapping[str, Any] | None = None, *,
                 _progress: GuidePageProgressV1 | None = None) -> dict[str, Any]:
    progress = _progress if _progress is not None else current_progress(run, page_id)
    result = dict(row or {})
    path = run.manifest.get("guide_page_progress", {}).get(page_id)
    if path is not None:
        result["output_progress"] = path
    if progress.partial_artifacts:
        result["partial_artifacts"] = [reference.model_dump(mode="json") for reference in progress.partial_artifacts]
    if not progress.saved_outputs:
        if progress.stage_error is not None:
            result.update(error_type=progress.stage_error["type"], failing_stage=progress.latest_stage,
                error_code=progress.stage_error.get("code", progress.stage_error["type"]),
                blockers=list(dict.fromkeys([*result.get("blockers", []), progress.stage_error["message"]])))
        return result
    roots = artifact_roots(run)
    selected = progress.selected_output or progress.saved_outputs[-1]
    saved = read_model(selected.saved, roots, SavedGuideOutputV1)
    result.update(saved.row(), saved_candidate=progress.saved_outputs[-1].model_dump(mode="json"),
                  selected_output=selected.model_dump(mode="json"),
                  output_progress=run.manifest["guide_page_progress"][page_id],
                  review_pending=progress.completed_review is None)
    result.pop("review", None)
    if progress.completed_review is not None:
        checked = read_model(progress.completed_review, roots, GuideReviewArtifactsV1)
        if checked.authoring != selected.authoring or checked.saved_output != selected.saved:
            raise ValueError("Selected manuscript and review record disagree")
        review = verify_artifact_binding(checked.review_result, roots).value
        result.update(review=checked.review_result.path, source_disposition=review["source_review"]["disposition"],
                      reader_dispositions=[item["review"]["disposition"] for item in review["reader_reviews"]])
    if selected.saved != progress.saved_outputs[-1].saved:
        candidate = read_model(progress.saved_outputs[-1].saved, roots, SavedGuideOutputV1)
        result["unreviewed_page"] = candidate.page.path
    if progress.stage_error is not None:
        result.update(status="incomplete", complete=False, error_type=progress.stage_error["type"],
                      error_code=progress.stage_error.get("code", progress.stage_error["type"]),
                      failing_stage=progress.latest_stage,
                      blockers=list(dict.fromkeys([*result.get("blockers", []), progress.stage_error["message"]])))
    return result


def record_stage_failure(run: Any, page_id: str, stage: str, error: Exception,
                         row: Mapping[str, Any] | None = None) -> dict[str, Any]:
    progress = current_progress(run, page_id)
    progress.latest_stage = stage
    progress.stage_error = {"type": type(error).__name__, "message": str(error),
                            "code": str(getattr(error, "code", type(error).__name__))}
    persistence_error = None
    try:
        save_progress(run, progress)
    except (ResearchRuntimeError, OSError) as failed_save:
        persistence_error = {"type": type(failed_save).__name__, "message": str(failed_save)}
    result = progress_row(run, page_id, {"status": "incomplete", "complete": False,
                                       "human_approval": False, **dict(row or {})}, _progress=progress)
    if persistence_error is not None:
        result["progress_persistence_error"] = persistence_error
    return result
