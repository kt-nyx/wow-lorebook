"""New descriptive caption proof survives ordinary guide assembly and reopening.

Use the existing authenticated-native archive fixture, not a second fake
publication route. The external native-process seam is supplied by that fixture;
captures, producer bindings, component reconstruction and links stay real.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_composition_artifacts import fixture

from pipeline.research.guide_aag_caption import draft_aag_caption
from pipeline.research.guide_aag_contracts import (
    AagObservationAssessmentV2,
    AagObservationAssessmentV3,
    AagObservationProposalV2,
    AagObservationProposalV3,
    build_aag_writer_brief,
)
from pipeline.research.guide_aag_research import research_aag_package
from pipeline.research.guide_authoring import BoundAuthorProse, finalize_bound_links
from pipeline.research.guide_authoring_artifacts import (
    GuideAuthoringArtifactsV1,
    GuideAuthoringArtifactsV2,
    HostCompositionProducerV2,
    artifact_roots,
    make_composition_producer,
    qualify_output,
    read_model,
    save_record,
    validate_authoring_artifacts,
)
from pipeline.research.guide_body import assemble_guide
from pipeline.research.guide_caption import CaptionAssignment, CaptionResult, PreparedCaption
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_delivery import original_delivery_receipt, packet_original_records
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
from pipeline.research.runtime import canonical_bytes, digest


def descriptive_composition(tmp_path, monkeypatch, *, split_origin=False, v3_visual=False):
    f = fixture(tmp_path, monkeypatch)
    run, basis = f.run, f.base.f.basis
    run.config = SimpleNamespace(editorial_input_target=12000)
    run.run_id = run.manifest["frozen"]["run_id"]
    visual_input = {}
    if v3_visual:
        from test_codex_research_client import Runner, _body, _client
        from test_visual_evidence import _acquisition

        from pipeline.research.guide_descriptive import _frame
        from pipeline.research.models import schema_for_model
        from pipeline.research.visual_evidence import (
            IMAGE_INPUT_PROFILE,
            AagVisualObservationV1,
            ImageApplicabilityV1,
            applicability_digest,
        )

        acquisition, image_store, _ = _acquisition(tmp_path)
        asset = acquisition.acquire("File:Test.png", operation_id="protected-caption-image")
        for raw_hash in (asset.bytes_sha256, asset.metadata_sha256, asset.acquisition_sha256):
            assert run.library.store.put_raw(image_store.get_raw(raw_hash)) == raw_hash
        eid = next(iter(f.owner.source_records))
        app = ImageApplicabilityV1(image_id=asset.id, frame_sha256=digest(_frame(basis)),
            depiction_key=basis.inventory.depiction_key, subject=basis.metadata.name,
            spatial_scope="The retained fictional test view only.", location_evidence_ids=[eid],
            depiction_evidence_ids=["metadata:" + asset.metadata_sha256 +
                "#/query/pages/0/revisions/0/slots/main/content"], opening_evidence_ids=[eid],
            status="qualified", reason="Mock source applicability under the existing native-authentication seam.")
        observation = AagVisualObservationV1(id="caption-view", image_ids=[asset.id],
            text="A teal surface fills the view.", subject=basis.metadata.name,
            spatial_scope=app.spatial_scope, use_qualification="No regional prevalence is implied.",
            applicability_sha256=applicability_digest([asset.id], [app]))
        visual_input = {"image_assets": [asset], "image_applicabilities": [app]}
        client_home = tmp_path / "image-native-client"
        client_home.mkdir()
        native_client, native_ledger, native_runner = _client(client_home, monkeypatch, Runner(),
            image_input_profile=IMAGE_INPUT_PROFILE)
        native_ledger.attach_run(run.run_id, max_calls=20, max_tokens=100000)

    def phase(page, name, role, model, instruction, packet, **kwargs):
        records = packet_original_records(packet)
        if model is AagObservationProposalV3:
            payload = model(notes=[{"key": "description", "kind": "description",
                "text": observation.text, "spatial_scope": observation.spatial_scope,
                "evidence_spans": [], "visual_observation_ids": [observation.id]}],
                selected_note_keys=["description"], orientation=None, writer_gaps=[],
                visual_observations=[observation])
        elif model is AagObservationAssessmentV3:
            payload = model(proposal_sha256=packet["proposal_sha256"], frame_sha256=packet["frame_sha256"],
                decisions=[{"note_key": "description", "decision": "approve", "evidence_ids": list(records),
                    "visual_observation_ids": [observation.id],
                    "reason": "The attached checked view supplies this scoped description."}],
                orientation_decision=None, writer_gaps=[])
        elif model is AagObservationProposalV2:
            eid, row = next(iter(records.items()))
            payload = model(notes=[{"key": "description", "kind": "description", "text": row["text"],
                "spatial_scope": "The selected source subject", "evidence_spans": [{"evidence_id": eid,
                    "start": 0, "end": len(row["text"]), "text": row["text"]}]}], writer_gaps=[])
        elif model is AagObservationAssessmentV2:
            payload = model(proposal_sha256=packet["proposal_sha256"], frame_sha256=packet["frame_sha256"],
                decisions=[{"note_key": "description", "decision": "approve", "evidence_ids": list(records),
                    "reason": "Fixture's checked literal description."}], writer_gaps=[])
        elif model is CaptionResult:
            payload = model(page_id=page, assignment_sha256=packet["assignment_sha256"],
                text=observation.text if v3_visual else f.caption.result.text,
                evidence_ids=[observation.id] if v3_visual else list(records), lore_links=[], writer_gaps=[],
                private_rationale="Retained fixture description, separate native caption owner.")
        else:
            raise AssertionError(model)
        kwargs["semantic_validator"](payload, set(records) | set(kwargs.get("visual_evidence_ids", ())))
        history = [{"role": "user", "content": canonical_bytes(packet).decode()}]
        path, operation = f"editorial/{page}/{name}.json", f"{page}-{name}-native"
        schema = model.__name__ + ".v1"
        if kwargs.get("image_attachments"):
            # Keep the existing preauthenticated terminal seam, while the real
            # subscription client serializes and reopens exact pixel receipts.
            # Runner is a fake process: this fixture makes no native/network call.
            terminal = "submit_aag_descriptive_notes" if model is AagObservationProposalV3 else "submit_aag_descriptive_check"
            native_runner.action = {"name": terminal, "arguments": payload.model_dump(mode="json")}
            body = _body(tools=[{"type": "function", "name": terminal, "description": "Submit checked fixture material",
                "strict": True, "parameters": schema_for_model(model)}])
            body.update(input=[{"role": "user", "content": canonical_bytes(packet).decode()}],
                instructions=instruction, input_images=kwargs["image_attachments"])
            native_client.perform_model_turn(body, operation_id=operation, run_id=run.run_id,
                run_dir=run.directory, role=role)
        artifact = {"header": {"schema_version": schema, "subject_id": page,
            "created_at": "2026-12-03T23:00:00+00:00", "model_operation_id": operation,
            "input_hashes": {"packet": digest({"packet": packet, "prior_history": None,
                "authorized_registry_corrections": None})}}, "payload": payload.model_dump(mode="json"),
            "history": history, "source_reads": [], "offered_evidence_ids": sorted(records),
            "original_delivery": original_delivery_receipt(records)}
        run.save(path, artifact)
        result = SimpleNamespace(payload=payload, actual_originals=records, history=history,
            delivered_history=tuple(history), artifact=artifact, packet=packet, path=path,
            artifact_path=path, operation_id=operation, root=_current_root(run))
        f.base.phases[path] = result
        return result

    run.phase = phase
    original_action = __import__("pipeline.research.guide_owner_inputs", fromlist=["authenticated_native_action"]).authenticated_native_action

    def fixture_native_action(root, operation, history):
        for item in f.base.phases.values():
            if item.artifact["header"].get("model_operation_id") != operation:
                continue
            assert item.artifact["history"] == list(history)
            terminal = {"AagObservationProposalV2.v1": "submit_aag_descriptive_notes",
                "AagObservationAssessmentV2.v1": "submit_aag_descriptive_check",
                "AagObservationProposalV3.v1": "submit_aag_descriptive_notes",
                "AagObservationAssessmentV3.v1": "submit_aag_descriptive_check",
                "CaptionResult.v1": "submit_guide_caption"}.get(item.artifact["header"].get("schema_version"))
            if terminal:
                return {"name": terminal, "arguments": item.artifact["payload"]}, list(history)
        return original_action(root, operation, history)

    monkeypatch.setattr("pipeline.research.guide_owner_inputs.authenticated_native_action", fixture_native_action)
    package = research_aag_package(run, basis, accepted_originals=f.owner.source_records,
        seed_sha256="a" * 64, max_turns=1, semantic_version=3 if v3_visual else 2, **visual_input)
    brief = build_aag_writer_brief(package, library=run.library)
    if split_origin:
        from copy import deepcopy
        from shutil import copytree

        origin_directory = tmp_path / "retained-description-origin"
        copytree(run.directory, origin_directory)
        origin_run_id = run.run_id
        run.run_id = origin_run_id + "-caption-child"
        run.manifest["frozen"] = {**deepcopy(run.manifest["frozen"]), "run_id": run.run_id}
        run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
        run.qualified_artifact_roots = {origin_run_id: origin_directory}
    caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
    bound, receipt = assemble_guide(f.body, caption, assignment=brief, selection=f.base.f.selection,
        plan=f.base.f.plan, library=run.library, lore_targets=[], source_packet=f.bound.source_packet)
    prepared = finalize_bound_links(bound, [], library=run.library)
    for key, value in (("caption_assignment_path", brief.model_dump(mode="json")),
        ("prepared_caption_path", caption.model_dump(mode="json")),
        ("composition_receipt_path", receipt.model_dump(mode="json")),
        ("assembled_draft_path", {"schema_version": "guide_host_composed_draft.v1", "payload": bound.draft.model_dump(mode="json")})):
        run.save(f.paths[key], value)
    bound_path = "editorial/zone-valley/guide-aag-bound.json"
    run.save(bound_path, bound.model_dump(mode="json"))
    output = save_guide_views(run, prepared, revision=8)
    producer = make_composition_producer(run, **f.paths)
    value = GuideAuthoringArtifactsV2(page_id=f.value.page_id, depiction_key=f.value.depiction_key,
        revision_key="8", producer=producer, selection=f.value.selection, plan_proposal=f.value.plan_proposal,
        prepared_plan=f.value.prepared_plan, draft=producer.assembled_draft,
        bound_prose=owner_producer_binding(run, bound_path),
        saved_output=GuideArtifactBinding.model_validate(output["saved_output"]), link_state="compiled", effective_links=None)
    return f, brief, caption, value, prepared


@pytest.mark.parametrize("split_origin", [False, True])
def test_new_native_caption_composes_and_reopens_through_normal_readers(tmp_path, monkeypatch, split_origin):
    f, brief, caption, value, prepared = descriptive_composition(tmp_path, monkeypatch, split_origin=split_origin)
    assert isinstance(value.producer, HostCompositionProducerV2)
    roots = artifact_roots(f.run, f.owner)
    assert validate_authoring_artifacts(value, roots) == prepared
    reference = qualify_output(f.run, value, owner=f.owner)
    loaded = read_model(reference, roots, GuideAuthoringArtifactsV1)
    assert loaded == value
    assert read_model(value.producer.caption_assignment, roots, CaptionAssignment) == brief
    assert read_model(value.producer.prepared_caption, roots, PreparedCaption) == caption
    assert prepared.page.at_a_glance.text == caption.result.text


def test_new_component_rejects_a_different_body_frame(tmp_path, monkeypatch):
    f, brief, caption, _, _ = descriptive_composition(tmp_path, monkeypatch)
    body = f.body.model_copy(deep=True)
    body.checked_boundary_sha256 = "0" * 64
    from pipeline.research.guide_body import _component_hash
    body.component_sha256 = _component_hash(body)
    with pytest.raises(ValueError, match="same page"):
        assemble_guide(body, caption, assignment=brief, selection=f.base.f.selection, plan=f.base.f.plan,
            library=f.run.library, lore_targets=[], source_packet=f.bound.source_packet)


def test_visual_caption_cold_qualifies_as_protected_manuscript_but_cannot_license_body(tmp_path, monkeypatch):
    f, brief, caption, value, prepared = descriptive_composition(tmp_path, monkeypatch, v3_visual=True)
    run = f.run
    assert caption.schema_version == "prepared_aag_caption.v3"
    assert not brief.source_records  # Its caption evidence really is visual-only.
    assert len(caption.package.image_deliveries) == 2
    roots = artifact_roots(run, f.owner)
    assert validate_authoring_artifacts(value, roots) == prepared
    reference = qualify_output(run, value, owner=f.owner)
    state_path = persist_current_owner_inputs(run, f.owner, depiction_key="standing",
        authoring_artifacts=value, authoring_reference=reference)
    root = _current_root(run)
    state = parse_owner_input_state(root.read(state_path, manifested=True)[0])
    bound = BoundAuthorProse.model_validate_json(canonical_bytes(
        root.read(value.bound_prose.path, manifested=True)[0]))

    def cold_inputs(artifacts, output_reference):
        current_root = _current_root(run)
        bundle = owner_bundle_from_state(state, current_root.read("run-manifest.json")[1])
        # The underlying fixture upgrades synthetic writer headers during setup.
        # Freeze their final real file bindings before entering the cold endpoint.
        bundle.native_phases = [current_root.read(ref.path, manifested=True)[1] for ref in bundle.native_phases]
        owner = _verified_owner_inputs(basis=f.owner.basis, entries=f.owner.entries, library=run.library,
            records=f.owner.source_records, by_owner=f.owner.by_owner,
            producer_bindings=f.owner.producer_bindings, selection=f.owner.selection,
            selection_proposal=f.owner.selection_proposal, provenance=bundle,
            artifact_roots={current_root.root_id: current_root.path})
        for phase in f.base.phases.values():
            phase.root = current_root
        loaded = replace(f.base.parent.loaded, library=run.library, owner_inputs=owner,
            artifact_roots=dict(owner.artifact_roots), raw_draft=bound.draft,
            original_draft_payload=bound.draft.model_dump(mode="json"), bound_prose=bound,
            prepared_draft=prepared, authoring_artifacts=artifacts, authoring_reference=output_reference)
        return loaded, owner

    loaded, owner = cold_inputs(value, reference)
    protected, _, qualification = qualified_protected_authoring_inputs(loaded, owner=owner,
        phases=list(f.base.phases.values()))
    assert protected is not None and qualification is not None
    protected.validate(library=run.library)
    qualification.validate(library=run.library)
    visual_id = brief.visual_observations[0].id
    assert protected.prepared_draft.page.at_a_glance.text == caption.result.text
    assert qualification.working_prepared.field_sources["/at_a_glance/text"] == caption.field_sources["/at_a_glance/text"]
    assert qualification.working_bound.source_packet["aag_visual_component"]["caption_component_sha256"] == caption.component_sha256
    assert visual_id not in qualification.record.source_closure_evidence_ids
    assert visual_id not in qualification.working_bound.offered_evidence_ids

    # Keep the original accepted manuscript and its immutable recipe untouched.
    # A distinct candidate body/native phase asks the same endpoint to accept a
    # visual citation for ordinary body prose. Recomputed hashes must not grant it.
    bad_body = f.body.model_copy(deep=True)
    bad_body.result.field_evidence[0].evidence_ids = [visual_id]
    bad_body.producer.operation_id += "-visual-borrow"
    bad_body.producer.artifact_path = "editorial/zone-valley/guide-body-visual-borrow.json"
    bad_body.producer.output_sha256 = digest(bad_body.result.model_dump(mode="json"))
    bad_body.component_sha256 = digest(bad_body.model_dump(mode="json", exclude={"component_sha256"}))
    original_phase = f.base.phases[f.body.producer.artifact_path]
    bad_phase = SimpleNamespace(**vars(original_phase))
    bad_phase.path = bad_phase.artifact_path = bad_body.producer.artifact_path
    bad_phase.operation_id = bad_body.producer.operation_id
    bad_phase.payload = bad_body.result
    bad_phase.artifact = deepcopy(original_phase.artifact)
    bad_phase.artifact["header"]["model_operation_id"] = bad_phase.operation_id
    bad_phase.artifact["payload"] = bad_body.result.model_dump(mode="json")
    f.base.phases[bad_phase.path] = bad_phase
    run.save(bad_phase.path, bad_phase.artifact)
    bad_body_path = "editorial/zone-valley/guide-prepared-body-visual-borrow.json"
    run.save(bad_body_path, bad_body.model_dump(mode="json"))
    bad_value = value.model_copy(deep=True)
    bad_value.producer.prepared_body = owner_producer_binding(run, bad_body_path)
    bad_value.producer.body_phase = owner_producer_binding(run, bad_phase.path)
    bad_reference = save_record(run, bad_value, category="test-rejected-authoring", page_id="zone-valley")
    bad_loaded, bad_owner = cold_inputs(bad_value, bad_reference)
    with pytest.raises(ValueError, match="not delivered|Undelivered|unknown evidence"):
        qualified_protected_authoring_inputs(bad_loaded, owner=bad_owner,
            phases=list(f.base.phases.values()))
