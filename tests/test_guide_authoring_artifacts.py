"""Exact saved outputs, producer identity and recovery under real artifact checks.

The shared parent fixtures have an explicit preauthenticated native-process seam.
This file keeps manifests, file bindings, source delivery, prose finalization,
six projections, owner persistence and progress validators real. The ordinary
native/cold service integration is exercised separately by the production author.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter, ValidationError
from test_guide_protected_authoring import authored_parent
from test_guide_review import ReviewRun
from test_guide_review_checkpoint import linked_parent

from pipeline.research.guide_authoring import (
    AuthorDraftPayload,
    bind_author_prose,
    finalize_bound_links,
    prepare_unlinked_draft,
)
from pipeline.research.guide_authoring_artifacts import (
    GuideAuthoringArtifactsV1,
    GuideReviewArtifactsV1,
    HostDerivationProducerV1,
    SavedGuideOutputV1,
    artifact_roots,
    current_progress,
    native_producer,
    progress_row,
    qualify_output,
    read_model,
    record_review,
    record_stage_failure,
    save_record,
    validate_authoring_artifacts,
    validate_saved_output,
)
from pipeline.research.guide_correction_authoring import rebind_unchanged_author_draft
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_entries import finalize_selection
from pipeline.research.guide_owner_inputs import (
    _current_root,
    _verified_owner_inputs,
    owner_bundle_from_state,
    owner_producer_binding,
    parse_owner_input_state,
    persist_current_owner_inputs,
    protected_authoring_inputs,
    qualified_loaded_review_inputs,
)
from pipeline.research.guide_review import review_guide
from pipeline.research.guide_workflow import save_guide_views
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration, _Run


def fixture(tmp_path, monkeypatch, *, linked=False, pending=False, correction=False):
    linked_fixture = linked_parent(tmp_path, monkeypatch) if linked else None
    parent = linked_fixture.parent if linked_fixture else authored_parent(tmp_path, monkeypatch)
    f = parent.f
    bound = linked_fixture.bound if linked_fixture else parent.loaded.bound_prose
    prepared = linked_fixture.prepared if linked_fixture else parent.loaded.prepared_draft
    if pending:
        prepared = prepare_unlinked_draft(bound, "Synthetic failed new-link repair")
    phases = {phase.path: phase for phase in (linked_fixture.phases if linked_fixture else parent.phases)}

    def flush():
        (f.run.directory / "run-manifest.json").write_bytes(canonical_bytes(f.run.manifest))

    def save(path, value):
        f.save(path, value)
        flush()

    f.run.save = save
    writer = parent.writer
    if correction:
        writer.path = "editorial/zone-valley/guide-correction-draft-0.json"
    writer.artifact_path = writer.path
    writer.operation_id = "synthetic-correction-writer" if correction else "synthetic-whole-writer"
    writer.payload = AuthorDraftPayload.model_validate(writer.artifact["payload"])
    writer.artifact["header"].update(schema_version="AuthorDraft.v1", model_operation_id=writer.operation_id)
    phases[writer.path] = writer
    save(writer.path, writer.artifact)
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase",
        lambda _root, path, **_kwargs: phases[path])
    artifacts = save_guide_views(f.run, prepared, revision=3, unlinked=pending)
    saved = GuideArtifactBinding.model_validate(artifacts["saved_output"])
    prefix = "editorial/zone-valley/"
    value = GuideAuthoringArtifactsV1(page_id="zone-valley", depiction_key="standing", revision_key="3",
        producer=native_producer(f.run, writer), selection=owner_producer_binding(f.run, prefix + "guide-selection.json"),
        plan_proposal=owner_producer_binding(f.run, f.phase.path),
        prepared_plan=owner_producer_binding(f.run, prefix + "prepared-guide-plan.json"),
        draft=owner_producer_binding(f.run, writer.path),
        bound_prose=owner_producer_binding(f.run, prefix + "guide-bound-prose-3.json"), saved_output=saved,
        link_state="pending" if pending else "compiled",
        effective_links=owner_producer_binding(f.run, linked_fixture.linker.path) if linked else None)
    return SimpleNamespace(parent=parent, f=f, run=f.run, owner=linked_fixture.owner if linked else parent.owner,
        writer=writer, phases=phases, prepared=prepared, bound=bound, artifacts=artifacts, value=value)


def completed_review(f, *, name="guide-review-result-3"):
    run = ReviewRun(next(iter(f.owner.source_records)))
    run.library = f.run.library
    result = review_guide(run, prepared_draft=f.prepared, selection=f.f.selection,
        prepared_plan=f.f.plan, basis=f.f.basis)
    for path, value in run.saved.items():
        f.run.save(path, value)
    for index, (path, call) in enumerate(zip(result.phase_paths, run.calls, strict=True)):
        payload = result.source_review if index == 0 else result.reader_reviews[index - 1].review
        f.run.save(path, {"header": {"subject_id": "zone-valley"},
            "history": [{"role": "user", "content": canonical_bytes(call[2]).decode()}],
            "payload": payload.model_dump(mode="json")})
    path = "editorial/zone-valley/" + name + ".json"
    value = TypeAdapter(type(result)).dump_python(result, mode="json")
    f.run.save(path, value)
    return path, value


@pytest.mark.parametrize("correction", [False, True])
def test_actual_native_phase_names_qualify_without_filename_selection(tmp_path, monkeypatch, correction):
    f = fixture(tmp_path, monkeypatch, correction=correction)
    reference = qualify_output(f.run, f.value, owner=f.owner)
    loaded = read_model(reference, artifact_roots(f.run, f.owner), GuideAuthoringArtifactsV1)
    assert loaded == f.value
    assert loaded.producer.phase.path == f.writer.path
    assert loaded.producer.operation_id == f.writer.operation_id
    assert f.writer.path in f.parent.authenticated
    assert current_progress(f.run, "zone-valley").saved_outputs[-1].authoring == reference


def test_equal_payloads_keep_actual_distinct_producers(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    first = qualify_output(f.run, f.value, owner=f.owner)
    duplicate = SimpleNamespace(**vars(f.writer))
    duplicate.path = duplicate.artifact_path = "editorial/zone-valley/guide-correction-draft-4.json"
    duplicate.operation_id = "synthetic-equal-payload-other-operation"
    duplicate.artifact = deepcopy(f.writer.artifact)
    duplicate.artifact["header"]["model_operation_id"] = duplicate.operation_id
    f.phases[duplicate.path] = duplicate
    f.run.save(duplicate.path, duplicate.artifact)
    second_value = f.value.model_copy(update={"producer": native_producer(f.run, duplicate),
        "draft": owner_producer_binding(f.run, duplicate.path)}, deep=True)
    second = qualify_output(f.run, second_value, owner=f.owner)
    assert first != second
    assert second_value.producer.payload_sha256 == f.value.producer.payload_sha256
    assert second_value.producer.operation_id != f.value.producer.operation_id
    assert validate_authoring_artifacts(second_value, artifact_roots(f.run, f.owner)) == f.prepared


@pytest.mark.parametrize("pending", [False, True])
def test_exact_six_views_and_unlinked_paths_round_trip(tmp_path, monkeypatch, pending):
    f = fixture(tmp_path, monkeypatch, linked=not pending, pending=pending)
    roots = artifact_roots(f.run, f.owner)
    saved = read_model(f.value.saved_output, roots, SavedGuideOutputV1)
    assert len(saved.views) == 6
    assert validate_saved_output(saved, roots) == f.prepared
    assert ("/unlinked/" in saved.page.path) is pending
    assert all(("/unlinked/" in view.json_artifact.path) is pending for view in saved.views.values())
    assert validate_authoring_artifacts(f.value, roots) == f.prepared
    qualify_output(f.run, f.value, owner=f.owner)
    assert progress_row(f.run, "zone-valley")["page"] == saved.page.path
    assert progress_row(f.run, "zone-valley")["review_pending"] is True


@pytest.mark.parametrize("fault", ["operation", "payload", "delivery", "phase_delivery", "subject", "draft_phase"])
def test_wrong_native_producer_or_delivery_rejects(tmp_path, monkeypatch, fault):
    f = fixture(tmp_path, monkeypatch)
    value = f.value.model_copy(deep=True)
    if fault == "operation":
        value.producer.operation_id = "another-operation"
    elif fault == "payload":
        value.producer.payload_sha256 = "0" * 64
    elif fault == "delivery":
        value.producer.delivery_sha256 = "0" * 64
    elif fault == "phase_delivery":
        f.writer.actual_originals = {}
    elif fault == "subject":
        f.writer.artifact["header"]["subject_id"] = "zone-foreign"
        f.run.save(f.writer.path, f.writer.artifact)
        value.producer.phase = value.draft = owner_producer_binding(f.run, f.writer.path)
    else:
        value.producer.phase = value.selection
    with pytest.raises(ValueError):
        validate_authoring_artifacts(value, artifact_roots(f.run, f.owner))


@pytest.mark.parametrize("fault", ["page", "view_hash", "formatted", "missing_view"])
def test_stale_saved_page_or_projection_rejects(tmp_path, monkeypatch, fault):
    f = fixture(tmp_path, monkeypatch)
    roots = artifact_roots(f.run, f.owner)
    value = read_model(f.value.saved_output, roots, SavedGuideOutputV1)
    if fault == "page":
        value.page_sha256 = "0" * 64
    elif fault == "view_hash":
        value.views["alliance-concealed"].display_sha256 = "0" * 64
    elif fault == "formatted":
        value.views["alliance-concealed"].formatted = value.views["horde-revealed"].json_artifact
    else:
        raw = value.model_dump(mode="json")
        raw["views"].pop("unknown-revealed")
        with pytest.raises(ValidationError, match="six exact views"):
            SavedGuideOutputV1.model_validate(raw)
        return
    with pytest.raises(ValueError):
        validate_saved_output(value, roots)


def test_actual_review_selects_exact_output_and_failure_keeps_newer_candidate_separate(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    authoring = qualify_output(f.run, f.value, owner=f.owner)
    review_path, _ = completed_review(f)
    reviewed = record_review(f.run, authoring=authoring, review_path=review_path, page_id="zone-valley", owner=f.owner)
    checked = read_model(reviewed, artifact_roots(f.run, f.owner), GuideReviewArtifactsV1)
    assert len(checked.reader_reviews) == 6 and len(checked.view_sha256) == 6
    selected = current_progress(f.run, "zone-valley").selected_output
    new_draft = f.bound.draft.model_copy(deep=True)
    new_draft.page.at_a_glance.text += " The institution endures."
    new_bound = bind_author_prose(new_draft, prepared_plan=f.f.plan, selection=f.f.selection,
        library=f.run.library, offered_evidence_ids=f.bound.offered_evidence_ids,
        lore_targets=f.bound.lore_targets, source_packet=f.bound.source_packet)
    new_prepared = finalize_bound_links(new_bound, new_draft.lore_links, library=f.run.library)
    candidate = save_guide_views(f.run, new_prepared, revision=4)
    recovered = record_stage_failure(f.run, "zone-valley", "review", ValueError("Synthetic later review failed"))
    assert recovered["page"] == f.artifacts["page"]
    assert recovered["unreviewed_page"] == candidate["page"]
    assert recovered["review"] == review_path
    assert recovered["complete"] is False and recovered["failing_stage"] == "review"
    assert current_progress(f.run, "zone-valley").selected_output == selected
    assert current_progress(f.run, "zone-valley").saved_outputs[-1].saved != selected.saved
    assert candidate["page_sha256"] != f.artifacts["page_sha256"]


@pytest.mark.parametrize("fault", ["page", "selection", "plan", "view"])
def test_stale_review_cannot_advance_selected_output(tmp_path, monkeypatch, fault):
    f = fixture(tmp_path, monkeypatch)
    authoring = qualify_output(f.run, f.value, owner=f.owner)
    review_path, value = completed_review(f)
    if fault == "view":
        value["views"][0]["display_sha256"] = "0" * 64
    else:
        value[fault + "_sha256"] = "0" * 64
    f.run.save(review_path, value)
    with pytest.raises(ValueError):
        record_review(f.run, authoring=authoring, review_path=review_path, page_id="zone-valley", owner=f.owner)
    progress = current_progress(f.run, "zone-valley")
    assert progress.selected_output is None and progress.completed_review is None


def test_review_cannot_select_another_pages_progress(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    authoring = qualify_output(f.run, f.value, owner=f.owner)
    review_path, _ = completed_review(f)
    with pytest.raises(ValueError):
        record_review(f.run, authoring=authoring, review_path=review_path, page_id="zone-foreign", owner=f.owner)
    progress = current_progress(f.run, "zone-foreign")
    assert progress.selected_output is None and progress.completed_review is None


def test_repeated_persistence_uses_returned_current_state_and_exact_unlinked_refs(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch, correction=True, pending=True)
    authoring = qualify_output(f.run, f.value, owner=f.owner)
    first = persist_current_owner_inputs(f.run, f.owner, depiction_key="standing",
        authoring_artifacts=f.value, authoring_reference=authoring)
    second = persist_current_owner_inputs(f.run, f.owner, depiction_key="standing", current_state_path=first)
    state = parse_owner_input_state(json.loads((f.run.directory / second).read_bytes()))
    assert state.authoring_output == authoring
    assert state.reviewed_output is None
    assert any(reference.path == f.artifacts["page"] for reference in state.immutable_inputs)
    assert "/unlinked/" in f.artifacts["page"]


def test_unreviewed_saved_candidate_cannot_borrow_a_supplied_older_review(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    recovered = record_stage_failure(f.run, "zone-valley", "persistence", OSError("Synthetic persistence failure"),
        {"review": "editorial/zone-valley/stale-review.json", "complete": True})
    assert recovered["page"] == f.artifacts["page"]
    assert recovered["review_pending"] is True and recovered["complete"] is False
    assert "review" not in recovered


def test_failure_before_any_saved_output_keeps_honest_empty_progress(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    recovered = record_stage_failure(f.run, "zone-unwritten", "writing", OSError("Synthetic save failure"))
    assert recovered["complete"] is False and recovered["human_approval"] is False
    assert recovered["failing_stage"] == "writing"
    assert "page" not in recovered and "review" not in recovered


def binding_only_child(tmp_path, monkeypatch, *, linked=False, inventory_changed=False):
    f = fixture(tmp_path / "parent", monkeypatch, linked=linked)
    if linked:
        linker = next(phase for phase in f.phases.values() if phase.path.endswith("guide-links-3.json"))
        linker.artifact["header"].update(schema_version="LinkRepair.v1", model_operation_id="synthetic-old-linker")
        f.run.save(linker.path, linker.artifact)
        f.value.effective_links = owner_producer_binding(f.run, linker.path)
    native_output = qualify_output(f.run, f.value, owner=f.owner)
    state_path = persist_current_owner_inputs(f.run, f.owner, depiction_key="standing",
        authoring_artifacts=f.value, authoring_reference=native_output)
    source_root = _current_root(f.run)
    state = parse_owner_input_state(source_root.read(state_path, manifested=True)[0])
    bundle = owner_bundle_from_state(state, source_root.read("run-manifest.json")[1])
    # Freeze the shared fixture's completed writer/linker headers before cold replay.
    bundle.native_phases = [source_root.read(ref.path, manifested=True)[1] for ref in bundle.native_phases]
    owner = _verified_owner_inputs(basis=f.owner.basis, entries=f.owner.entries, library=f.owner.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner, producer_bindings=f.owner.producer_bindings,
        selection=f.owner.selection, selection_proposal=f.owner.selection_proposal,
        provenance=bundle, artifact_roots={source_root.root_id: source_root.path})
    loaded = replace(f.parent.loaded, owner_inputs=owner, artifact_roots=dict(owner.artifact_roots),
        raw_draft=f.bound.draft, original_draft_payload=f.bound.draft.model_dump(mode="json"),
        bound_prose=f.bound, prepared_draft=f.prepared, authoring_artifacts=f.value, authoring_reference=native_output)
    protected, owner = protected_authoring_inputs(loaded, owner=owner, phases=list(f.phases.values()))
    protected.validate(library=loaded.library)
    selection_proposal = owner.selection_proposal.model_copy(deep=True)
    if inventory_changed:
        selection_proposal.coverage[0].complete = False
        selection_proposal.coverage[0].reason = "Synthetic current owner retains an unresolved coverage gap."
    selection = finalize_selection(selection_proposal, basis=owner.basis, entries=owner.entries, library=owner.library)
    rebound = rebind_unchanged_author_draft(original_draft_payload=protected.original_draft_payload,
        prior_bound=protected.bound_prose, plan_proposal=protected.plan_proposal,
        parent_plan=protected.prepared_plan, parent_selection=protected.selection,
        parent_plan_proposal_sha256=digest(protected.plan_proposal.model_dump(mode="json")),
        selection=selection, depiction_key="standing", library=f.run.library,
        offered_evidence_ids=protected.bound_prose.offered_evidence_ids,
        lore_targets=protected.bound_prose.lore_targets,
        source_packet={**protected.bound_prose.source_packet, "host_revalidation": "binding-only child"},
        required_account_keys={"institution"}, allowed_account_keys={"institution"},
        retained_link_repair=protected.retained_link_repair)
    directory = tmp_path / "child"
    directory.mkdir()
    frozen = {"run_id": "research-codex-binding-only-child"}
    child = _Run(directory, None, None, frozen["run_id"], ResearchConfiguration(publication_format="guide-v2"),
        f.run.library, None, {"schema_version": "research_run.v1", "frozen": frozen,
                             "frozen_digest": digest(frozen), "artifacts": {}}, None)
    child.owner_producer_root = source_root
    prefix = "editorial/zone-valley/"
    child.save(prefix + "guide-selection.json", selection.model_dump(mode="json"))
    if inventory_changed:
        selector_path = prefix + "correction-entry-selection.json"
        selector = SimpleNamespace(path=selector_path, packet={"child_guides": []},
            artifact={"header": {"subject_id": "zone-valley"}, "payload": selection_proposal.model_dump(mode="json")},
            actual_originals=dict(owner.source_records))
        child.save(selector_path, selector.artifact)
        selector.root = _current_root(child)
        f.phases[selector_path] = selector
        provenance = owner.provenance.model_copy(deep=True)
        provenance.selection_proposal, provenance.selection = selection_proposal, selection
        provenance.producers.selection_proposal = owner_producer_binding(child, selector_path)
        provenance.producers.selection = owner_producer_binding(child, prefix + "guide-selection.json")
        provenance.native_phases.append(provenance.producers.selection_proposal)
        owner = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=owner.library,
            records=owner.source_records, by_owner=owner.by_owner, producer_bindings=owner.producer_bindings,
            selection=selection, selection_proposal=selection_proposal,
            provenance=provenance, artifact_roots=artifact_roots(child, owner))
    child.save(prefix + "prepared-guide-plan.json", rebound.plan.model_dump(mode="json"))
    child.save(prefix + "guide-bound-prose-0.json", rebound.bound.model_dump(mode="json"))
    child.save("correction/host-bound-draft.json", rebound.bound.draft.model_dump(mode="json"))
    child.save("correction/authoring-receipt.json", rebound.receipt.model_dump(mode="json"))
    predecessor = save_record(child, protected.recipe, category="protected-authoring", page_id="zone-valley")
    artifacts = save_guide_views(child, rebound.prepared, revision=0)
    receipt = owner_producer_binding(child, "correction/authoring-receipt.json")
    value = GuideAuthoringArtifactsV1(page_id="zone-valley", depiction_key="standing", revision_key="0",
        producer=HostDerivationProducerV1(derivation="binding_only", predecessors=[predecessor], receipt=receipt),
        selection=owner_producer_binding(child, prefix + "guide-selection.json"),
        plan_proposal=protected.recipe.plan_proposal,
        prepared_plan=owner_producer_binding(child, prefix + "prepared-guide-plan.json"),
        draft=owner_producer_binding(child, "correction/host-bound-draft.json"),
        bound_prose=owner_producer_binding(child, prefix + "guide-bound-prose-0.json"),
        saved_output=GuideArtifactBinding.model_validate(artifacts["saved_output"]), link_state="compiled",
        effective_links=receipt, predecessor=predecessor, derivation_receipt=receipt)
    output = qualify_output(child, value, owner=owner)
    roots = artifact_roots(child, owner)
    owner = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=owner.library,
        records=owner.source_records, by_owner=owner.by_owner, producer_bindings=owner.producer_bindings,
        selection=owner.selection, selection_proposal=owner.selection_proposal,
        provenance=owner.provenance, artifact_roots=roots)
    child_loaded = replace(loaded, parent_run_id=child.run_id, owner_inputs=owner,
        artifact_roots=roots, source_seed_path=tmp_path / "child-seed/capture-input.json",
        selection=selection, selection_proposal=selection_proposal,
        raw_draft=rebound.bound.draft, original_draft_payload=rebound.bound.draft.model_dump(mode="json"),
        bound_prose=rebound.bound, prepared_draft=rebound.prepared, prepared_plan=rebound.plan,
        authoring_artifacts=value, authoring_reference=output)
    return SimpleNamespace(f=f, child=child, loaded=child_loaded, owner=owner, output=output,
        value=value, rebound=rebound, roots=roots)


@pytest.mark.parametrize("linked,inventory_changed", [(False, False), (True, False), (False, True)])
def test_binding_only_host_v2_cold_replay_keeps_host_producer(tmp_path, monkeypatch, linked, inventory_changed):
    f = binding_only_child(tmp_path, monkeypatch, linked=linked, inventory_changed=inventory_changed)
    protected, inherited = protected_authoring_inputs(f.loaded, owner=f.owner,
        phases=list(f.f.phases.values()))
    protected.validate(library=f.loaded.library)
    inherited.validate()
    assert protected.recipe.schema_version == "guide_protected_authoring.v2"
    assert protected.recipe.authoring_output == f.output
    assert protected.bound_prose == f.rebound.bound
    assert protected.prepared_draft == f.rebound.prepared
    record = read_model(f.output, f.roots, GuideAuthoringArtifactsV1)
    assert record.producer.kind == "host_derivation" and record.producer.derivation == "binding_only"
    assert record.draft.path == "correction/host-bound-draft.json"
    assert protected.original_draft_payload == f.f.bound.draft.model_dump(mode="json")
    review_loaded = replace(f.loaded, owner_inputs=inherited, protected_authoring=protected,
        artifact_roots=dict(inherited.artifact_roots), artifact_roles=tuple(
            role.model_copy(update={"artifacts": (f.value.prepared_plan,)}) if role.role == "prepared_plan" else
            role.model_copy(update={"artifacts": (f.value.plan_proposal,)}) if role.role == "plan_proposal" else role
            for role in f.loaded.artifact_roles))
    review = qualified_loaded_review_inputs(review_loaded)
    assert review.protected_authoring.recipe.authoring_output == f.output
    assert read_model(f.output, inherited.artifact_roots, GuideAuthoringArtifactsV1).producer == record.producer
    assert "correction/host-bound-draft.json" not in f.f.parent.authenticated
    if inventory_changed:
        assert review.planning_inputs.host_authoring is protected
        assert protected.selection.inventory_complete != f.f.owner.selection.inventory_complete
    if linked:
        assert protected.retained_link_repair.bound_prose_sha256 == f.f.bound.bound_prose_sha256
        assert protected.retained_link_repair.bound_prose_sha256 != protected.bound_prose.bound_prose_sha256


def test_binding_only_host_cold_replay_rejects_changed_original_receipt(tmp_path, monkeypatch):
    f = binding_only_child(tmp_path, monkeypatch)
    receipt = f.rebound.receipt.model_copy(update={"original_bound_prose_sha256": "0" * 64})
    f.child.save("correction/changed-authoring-receipt.json", receipt.model_dump(mode="json"))
    changed_ref = owner_producer_binding(f.child, "correction/changed-authoring-receipt.json")
    changed = f.value.model_copy(update={"derivation_receipt": changed_ref, "effective_links": changed_ref,
        "producer": f.value.producer.model_copy(update={"receipt": changed_ref})}, deep=True)
    with pytest.raises(ValueError, match="explicit predecessor inputs"):
        qualify_output(f.child, changed, owner=f.owner)
