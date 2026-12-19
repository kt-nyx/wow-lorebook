"""Cold composition replay keeps both native writers and exact source proof.

The shared archive fixture explicitly supplies the preauthenticated native
process seam. Source captures, file manifests, components, assembly, six views,
owner persistence and central saved/evaluation readers remain real.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_authoring_artifacts import fixture as legacy_fixture
from test_guide_body import caption_for

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore
from pipeline.research.guide_authoring import finalize_bound_links
from pipeline.research.guide_authoring_artifacts import (
    GuideAuthoringArtifactsV1,
    GuideAuthoringArtifactsV2,
    artifact_roots,
    make_composition_producer,
    qualify_output,
    read_model,
    validate_authoring_artifacts,
)
from pipeline.research.guide_body import GuideBodyDraftPayload, assemble_guide, finalize_body
from pipeline.research.guide_caption import (
    build_caption_assignment,
    caption_packet,
    finalize_caption,
)
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_correction_inputs import _restore_records
from pipeline.research.guide_delivery import original_delivery_receipt
from pipeline.research.guide_owner_inputs import (
    _current_root,
    _verified_owner_inputs,
    owner_bundle_from_state,
    owner_producer_binding,
    parse_owner_input_state,
    persist_current_owner_inputs,
    qualified_protected_authoring_inputs,
)
from pipeline.research.guide_workflow import save_guide_views
from pipeline.research.inputs import _copy_view
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, monkeypatch):
    f = legacy_fixture(tmp_path, monkeypatch)
    original = f.run.library
    store = CaptureStore(f.run.directory / "sources/objects")
    _copy_view(original.store, store, original.source_view)
    library = CaptureLibrary(store, original.source_view, bindings=original.manifest()["bindings"])
    _restore_records(library, list(f.owner.source_records.values()))
    f.run.library = library
    records = dict(f.owner.source_records)
    raw = f.bound.draft.model_dump(mode="json")
    raw["page"].pop("at_a_glance")
    raw["field_evidence"] = [row for row in raw["field_evidence"] if row["field_path"] != "/at_a_glance/text"]
    payload = GuideBodyDraftPayload.model_validate(raw)
    packet = {"source_records": list(records.values()), "guide_selection": f.f.selection.model_dump(mode="json"),
              "prepared_plan": f.f.plan.model_dump(mode="json"), "brief": f.f.basis.brief.model_dump(mode="json"),
              "independent_boundary": f.f.basis.boundary.model_dump(mode="json"),
              "checked_source_frame": {"depiction_key": "standing",
                "checked_opening_sha256": digest(f.f.basis.brief.depiction.model_dump(mode="json")),
                "checked_boundary_sha256": digest(f.f.basis.boundary.model_dump(mode="json"))}}
    body_phase = SimpleNamespace(payload=payload, actual_originals=records,
        history=[{"role": "user", "content": canonical_bytes(packet).decode()}],
        operation_id="independent-body-operation", artifact_path="editorial/zone-valley/guide-body-0.json")
    body = finalize_body(body_phase, selection=f.f.selection, plan=f.f.plan, library=library)
    assignment, caption, caption_phase = caption_for(f.f.selection, f.f.plan, library, records,
                                                    name="guide-caption-0")
    assignment = build_caption_assignment(page_id=f.f.selection.page_id, page_kind="zone", page_name=f.f.selection.name,
        depiction_key="standing", checked_opening=f.f.basis.brief.depiction, boundary=f.f.basis.boundary,
        observations=assignment.observations, accepted_originals=records, library=library)
    caption_phase.payload.assignment_sha256 = digest(assignment.model_dump(mode="json"))
    caption_phase.actual_originals = {row["evidence_id"]: row for row in assignment.source_records}
    caption = finalize_caption(caption_phase, assignment=assignment, library=library)
    caption_phase.history = [{"role": "user", "content": canonical_bytes(caption_packet(assignment, library=library)).decode()}]
    for phase, schema in ((caption_phase, "CaptionResult.v1"), (body_phase, "GuideBodyDraft.v1")):
        phase.path = phase.artifact_path
        phase.packet = json.loads(phase.history[0]["content"])
        phase.delivered_history = tuple(phase.history)
        phase.artifact = {"header": {"schema_version": schema, "subject_id": "zone-valley",
            "created_at": "2026-11-01T00:00:03+00:00",
            "model_operation_id": phase.operation_id,
            "input_hashes": {"packet": digest({"packet": phase.packet, "prior_history": None, "authorized_registry_corrections": None})}},
            "history": phase.history, "payload": phase.payload.model_dump(mode="json"), "source_reads": [],
            "offered_evidence_ids": sorted(phase.actual_originals), "original_delivery": original_delivery_receipt(phase.actual_originals)}
        f.run.save(phase.path, phase.artifact)
        phase.root = _current_root(f.run)
        f.phases[phase.path] = phase
    bound, receipt = assemble_guide(body, caption, assignment=assignment, selection=f.f.selection, plan=f.f.plan,
        library=library, lore_targets=[], source_packet=packet)
    prepared = finalize_bound_links(bound, [], library=library)
    paths = {
        "caption_assignment_path": "editorial/zone-valley/guide-caption-assignment-0.json",
        "prepared_caption_path": "editorial/zone-valley/guide-prepared-caption-0.json",
        "prepared_body_path": "editorial/zone-valley/guide-prepared-body-0.json",
        "composition_receipt_path": "editorial/zone-valley/guide-composition-5.json",
        "assembled_draft_path": "editorial/zone-valley/guide-draft-5.json",
    }
    for path, value in ((paths["caption_assignment_path"], assignment.model_dump(mode="json")),
                        (paths["prepared_caption_path"], caption.model_dump(mode="json")),
                        (paths["prepared_body_path"], body.model_dump(mode="json")),
                        (paths["composition_receipt_path"], receipt.model_dump(mode="json")),
                        (paths["assembled_draft_path"], {"schema_version": "guide_host_composed_draft.v1", "payload": bound.draft.model_dump(mode="json")})):
        f.run.save(path, value)
    bound_path = "editorial/zone-valley/guide-bound-prose-5.json"
    f.run.save(bound_path, bound.model_dump(mode="json"))
    artifacts = save_guide_views(f.run, prepared, revision=5)
    producer = make_composition_producer(f.run, **paths)
    authored = GuideAuthoringArtifactsV2(page_id="zone-valley", depiction_key="standing", revision_key="5",
        producer=producer, selection=f.value.selection, plan_proposal=f.value.plan_proposal,
        prepared_plan=f.value.prepared_plan, draft=producer.assembled_draft,
        bound_prose=owner_producer_binding(f.run, bound_path),
        saved_output=GuideArtifactBinding.model_validate(artifacts["saved_output"]), link_state="compiled", effective_links=None)
    return SimpleNamespace(base=f, run=f.run, owner=f.owner, value=authored, body=body, caption=caption,
        assignment=assignment, bound=bound, receipt=receipt, prepared=prepared, paths=paths)


def test_composition_is_qualified_and_cold_read_through_existing_v1_consumer(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    roots = artifact_roots(f.run, f.owner)
    assert validate_authoring_artifacts(f.value, roots) == f.prepared
    reference = qualify_output(f.run, f.value, owner=f.owner)
    loaded = read_model(reference, roots, GuideAuthoringArtifactsV1)
    assert isinstance(loaded, GuideAuthoringArtifactsV2)
    assert loaded == f.value
    assert f.value.producer.caption_phase.path in f.base.parent.authenticated
    assert f.value.producer.body_phase.path in f.base.parent.authenticated
    assert f.value.draft not in (f.value.producer.caption_phase, f.value.producer.body_phase)


def test_owner_persistence_preserves_component_and_native_bindings(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    reference = qualify_output(f.run, f.value, owner=f.owner)
    path = persist_current_owner_inputs(f.run, f.owner, depiction_key="standing",
        authoring_artifacts=f.value, authoring_reference=reference)
    state = parse_owner_input_state(_current_root(f.run).read(path, manifested=True)[0])
    assert state.authoring_output == reference
    assert f.value.producer.caption_phase in state.immutable_inputs
    assert f.value.producer.body_phase in state.immutable_inputs
    assert f.value.producer.caption_assignment in state.immutable_inputs
    assert f.value.producer.prepared_caption in state.immutable_inputs
    assert f.value.producer.prepared_body in state.immutable_inputs
    assert f.value.producer.composition_receipt in state.immutable_inputs


def test_composed_manuscript_cold_qualifies_for_preserved_owner_work(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    reference = qualify_output(f.run, f.value, owner=f.owner)
    path = persist_current_owner_inputs(f.run, f.owner, depiction_key="standing",
        authoring_artifacts=f.value, authoring_reference=reference)
    root = _current_root(f.run)
    state = parse_owner_input_state(root.read(path, manifested=True)[0])
    bundle = owner_bundle_from_state(state, root.read("run-manifest.json")[1])
    # The shared synthetic fixture upgrades an old writer header after binding
    # its initial bundle. Freeze those exact synthetic bytes before cold replay.
    bundle.native_phases = [root.read(ref.path, manifested=True)[1] for ref in bundle.native_phases]
    owner = _verified_owner_inputs(basis=f.owner.basis, entries=f.owner.entries, library=f.run.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner, producer_bindings=f.owner.producer_bindings,
        selection=f.owner.selection, selection_proposal=f.owner.selection_proposal,
        provenance=bundle, artifact_roots={root.root_id: root.path})
    loaded = replace(f.base.parent.loaded, library=f.run.library, owner_inputs=owner, artifact_roots=dict(owner.artifact_roots),
        raw_draft=f.bound.draft, original_draft_payload=f.bound.draft.model_dump(mode="json"), bound_prose=f.bound,
        prepared_draft=f.prepared, authoring_artifacts=f.value, authoring_reference=reference)
    protected, _, qualification = qualified_protected_authoring_inputs(loaded, owner=owner, phases=list(f.base.phases.values()))
    protected.validate(library=loaded.library)
    assert qualification is not None
    qualification.validate(library=loaded.library)
    assert protected.bound_prose == f.bound and protected.prepared_draft == f.prepared
    assert protected.recipe.author_draft == f.value.producer.assembled_draft


@pytest.mark.parametrize("fault", ["native-as-host", "same-producer", "caption-input", "body-delivery", "receipt", "caption-proof", "reader"])
def test_composition_rejects_changed_or_counterfeit_components(tmp_path, monkeypatch, fault):
    f = fixture(tmp_path, monkeypatch)
    value = f.value.model_copy(deep=True)
    producer = value.producer
    if fault == "same-producer":
        producer.body_phase = producer.caption_phase
    else:
        ref = {"native-as-host": producer.assembled_draft, "caption-input": producer.caption_phase,
               "body-delivery": producer.body_phase, "receipt": producer.composition_receipt,
               "caption-proof": producer.prepared_caption, "reader": producer.source_reader}[fault]
        raw = deepcopy(_current_root(f.run).read(ref.path)[0])
        if fault == "native-as-host":
            raw["header"] = {"schema_version": "AuthorDraft.v1"}
        elif fault == "caption-input":
            f.base.phases[ref.path].artifact["header"]["input_hashes"]["packet"] = "0" * 64
            raw = f.base.phases[ref.path].artifact
        elif fault == "body-delivery":
            f.base.phases[ref.path].actual_originals = {}
        elif fault == "receipt":
            raw["field_owners"]["/at_a_glance/text"] = "body"
        elif fault == "caption-proof":
            raw["field_sources"] = {}
        else:
            raw["reader"]["view_digest"] = "0" * 64
        if fault != "body-delivery":
            f.run.save(ref.path, raw)
            changed = owner_producer_binding(f.run, ref.path)
            field = {"native-as-host": "assembled_draft", "caption-input": "caption_phase", "receipt": "composition_receipt",
                     "caption-proof": "prepared_caption", "reader": "source_reader"}[fault]
            setattr(producer, field, changed)
            if fault == "native-as-host":
                value.draft = changed
    with pytest.raises(ValueError):
        validate_authoring_artifacts(value, artifact_roots(f.run, f.owner))


def test_v2_public_selection_plan_and_exported_body_context_cold_qualify_together(tmp_path, monkeypatch):
    from test_guide_public_selection import assessment_for, proposal_for

    from pipeline.research.guide_authoring import (
        PlanProposalV2,
        finalize_guide_plan,
        owner_question_maps,
        planning_question_packet,
    )
    from pipeline.research.guide_public_selection import (
        effective_public_obligations,
        freeze_public_selection,
    )
    from pipeline.research.guide_public_selection_io import (
        public_selection_assignment_from_owner,
        public_selection_producer_receipt,
    )
    from pipeline.research.guide_question_dependencies import (
        OwnerQuestionRef,
        PlanQuestionDependency,
    )
    from pipeline.research.guide_writer_context import build_writer_assignment

    f = fixture(tmp_path, monkeypatch)
    run, source = f.run, f.base.f
    assignment = public_selection_assignment_from_owner(f.owner, basis=source.basis, selection=source.selection, library=run.library)
    public_fixture = SimpleNamespace(assignment=assignment, eid=next(iter(f.owner.source_records)))
    proposal = proposal_for(public_fixture)
    assessment = assessment_for(public_fixture, proposal)
    originals = {row["evidence_id"]: row for row in assignment.source_records}
    selected = freeze_public_selection(proposal, assessment, assignment=assignment, library=run.library,
        proposer_originals=originals, assessor_originals=originals)
    effective = effective_public_obligations(selected, assignment=assignment, library=run.library,
        proposer_originals=originals, assessor_originals=originals)

    def native(path, payload, packet, records, operation, schema):
        history = [{"role": "user", "content": canonical_bytes(packet).decode()}]
        artifact = {"header": {"subject_id": "zone-valley", "schema_version": schema,
            "created_at": "2026-11-01T00:00:04+00:00", "model_operation_id": operation,
            "input_hashes": {"packet": digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None})}},
            "history": history, "payload": payload.model_dump(mode="json"), "source_reads": [],
            "offered_evidence_ids": sorted(records), "original_delivery": original_delivery_receipt(records)}
        run.save(path, artifact)
        phase = SimpleNamespace(path=path, artifact_path=path, packet=packet, artifact=artifact,
            history=history, delivered_history=tuple(history), actual_originals=records, payload=payload,
            operation_id=operation, root=_current_root(run))
        f.base.phases[path] = phase
        return phase

    prefix = "editorial/zone-valley/"
    native(prefix + "guide-public-selection.json", proposal, assignment.model_dump(mode="json"), originals,
        "public-proposer", "PublicSelectionProposal.v1")
    native(prefix + "guide-public-selection-check.json", assessment,
        {**assignment.model_dump(mode="json"), "proposal": proposal.model_dump(mode="json"),
         "proposal_sha256": selected.proposal_sha256}, originals, "public-checker", "PublicSelectionAssessment.v1")
    run.save(prefix + "guide-public-selection-accepted.json", selected.model_dump(mode="json"))
    public_receipt = public_selection_producer_receipt(run, assignment=assignment, selection_result=selected)
    origin, current = owner_question_maps(source.basis, f.owner)
    dependencies = [PlanQuestionDependency(key="dependency-" + str(index),
        question_ref=OwnerQuestionRef(owner=row.owner, key=row.question.key,
            question_sha256=digest(origin[row.owner, row.question.key].model_dump(mode="json"))),
        dependent_keys=tuple(row.question.affected_keys)) for index, row in enumerate(assignment.remaining_dependencies)]
    plan_proposal = PlanProposalV2(main_story=source.proposal.main_story, chapters=source.proposal.chapters,
                                   question_dependencies=dependencies)
    plan = finalize_guide_plan(plan_proposal, selection=source.selection, depiction_key="standing", library=run.library,
        offered_evidence_ids=f.owner.source_records, required_account_keys=effective.history_account_keys,
        allowed_account_keys=effective.allowed_account_keys, effective_public_obligations=effective,
        origin_questions=origin, current_questions=current)
    plan_packet = {**source.phase.packet, "brief": effective.public_brief.model_dump(mode="json"),
        "independent_boundary": effective.public_boundary.model_dump(mode="json"),
        "effective_public_obligations": effective.packet(), "public_selection_producers": public_receipt.model_dump(mode="json"),
        "owner_question_dependencies": planning_question_packet(current, origin_questions=origin),
        "required_chapter_account_keys": sorted(effective.history_account_keys),
        "allowed_chapter_account_keys": sorted(effective.allowed_account_keys)}
    planner = native(prefix + "guide-plan-v2.json", plan_proposal, plan_packet, dict(f.owner.source_records),
        "public-plan", "PlanProposalV2.v1")
    plan_path = prefix + "prepared-guide-plan-v2.json"
    run.save(plan_path, plan.model_dump(mode="json"))
    writer_assignment = build_writer_assignment(source.basis, source.selection, f.owner.entries, f.owner.selection_proposal,
        plan_proposal=plan_proposal, prepared_plan=plan, publication_scope={}, projection_version="v2",
        effective_public_obligations=effective)
    packet = {**writer_assignment.packet(), "source_records": list(f.owner.source_records.values()),
        "public_selection_producers": public_receipt.model_dump(mode="json"),
        "checked_source_frame": {"depiction_key": "standing", "checked_opening_sha256": digest(source.basis.brief.depiction.model_dump(mode="json")),
            "checked_boundary_sha256": digest(source.basis.boundary.model_dump(mode="json"))}}
    body_phase = native(prefix + "guide-body-v2.json", f.body.result, packet, dict(f.owner.source_records),
        "public-body", "GuideBodyDraft.v1")
    body = finalize_body(body_phase, selection=source.selection, plan=plan, library=run.library)
    bound, receipt = assemble_guide(body, f.caption, assignment=f.assignment, selection=source.selection, plan=plan,
        library=run.library, lore_targets=[], source_packet=packet)
    prepared = finalize_bound_links(bound, [], library=run.library)
    run.save(f.paths["prepared_body_path"], body.model_dump(mode="json"))
    run.save(f.paths["composition_receipt_path"], receipt.model_dump(mode="json"))
    run.save(f.paths["assembled_draft_path"], {"schema_version": "guide_host_composed_draft.v1", "payload": bound.draft.model_dump(mode="json")})
    bound_path = prefix + "guide-bound-prose-6.json"
    run.save(bound_path, bound.model_dump(mode="json"))
    outputs = save_guide_views(run, prepared, revision=6)
    producer = make_composition_producer(run, **f.paths)
    value = GuideAuthoringArtifactsV2(page_id="zone-valley", depiction_key="standing", revision_key="6", producer=producer,
        selection=f.value.selection, plan_proposal=owner_producer_binding(run, planner.path),
        prepared_plan=owner_producer_binding(run, plan_path), draft=producer.assembled_draft,
        bound_prose=owner_producer_binding(run, bound_path), saved_output=GuideArtifactBinding.model_validate(outputs["saved_output"]),
        link_state="compiled", effective_links=None)
    from pipeline.research.guide_owner_inputs import _qualified_planning_inputs

    root = _current_root(run)
    planning = _qualified_planning_inputs(f.owner, root=root, native_root=root, phase=planner,
        prepared=owner_producer_binding(run, plan_path), basis=source.basis, depiction_key="standing", library=run.library)
    planning.validate(basis=source.basis, selection=source.selection, depiction_key="standing", library=run.library,
        required_account_keys=effective.history_account_keys, allowed_account_keys=effective.allowed_account_keys, mode=plan.mode)
    assert validate_authoring_artifacts(value, artifact_roots(run, f.owner)) == prepared
    assert qualify_output(run, value, owner=f.owner)
