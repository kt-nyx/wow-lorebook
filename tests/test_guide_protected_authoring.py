"""An entry return protects old prose without promoting its old selection."""
import json
from dataclasses import fields, replace
from types import SimpleNamespace

import pytest
from test_guide_authoring import draft_for, plain_page
from test_guide_correction_contracts import correction as correction
from test_guide_planning_inputs import fixture, token_for

from pipeline.addon.guide_v2 import validate_guide
from pipeline.research.guide_authoring import (
    LoreLinkOccurrence,
    bind_author_prose,
    finalize_bound_links,
    planned_field_evidence_paths,
    prepare_unlinked_draft,
    writer_packet_projection,
)
from pipeline.research.guide_correction_contracts import GuideCorrectionInputRole
from pipeline.research.guide_correction_inputs import LoadedCorrectionInputs
from pipeline.research.guide_owner_inputs import (
    GuideOwnerInputBundle,
    GuideOwnerInputState,
    OwnerInputProducers,
    OwnerSourceSegment,
    _current_root,
    _verified_owner_inputs,
    owner_state,
    protected_authoring_inputs,
)
from pipeline.research.runtime import canonical_bytes, digest


def authored_parent(tmp_path, monkeypatch, *, pending=False):
    f = fixture(tmp_path, monkeypatch)

    def save_current(name, value):
        f.save(name, value)
        (f.run.directory / "run-manifest.json").write_bytes(canonical_bytes(f.run.manifest))

    f.run.save = save_current
    # Explicit synthetic chronology, saved before any producer bindings freeze.
    f.phase.artifact["header"]["created_at"] = "2026-11-01T00:00:00+00:00"
    f.save(f.phase.path, f.phase.artifact)
    owner = token_for(f).owner_inputs
    page = plain_page().model_dump(mode="json")
    page.update(zone_id=f.selection.page_id, name=f.selection.name, wiki_url=f.selection.wiki_url,
        landmarks=[], story_invitations=[])
    for chapter, planned in zip(page["history_sections"], f.plan.plan.chapters, strict=True):
        chapter["id"] = planned.id
    draft = draft_for(validate_guide(page), next(iter(owner.source_records)))
    if pending:
        draft.lore_links = [LoreLinkOccurrence(field_path="/at_a_glance/text",
            exact_phrase=draft.page.at_a_glance.text.split()[0], target_id="unavailable-native-target")]
    packet = {"source_records": list(owner.source_records.values()), "approved_lore_targets": []}
    bound = bind_author_prose(draft, prepared_plan=f.plan, selection=f.selection, library=f.run.library,
        offered_evidence_ids=set(owner.source_records), lore_targets=[], source_packet=packet)
    if pending:
        try:
            finalize_bound_links(bound, draft.lore_links, library=f.run.library)
        except ValueError as error:
            prepared = prepare_unlinked_draft(bound, str(error))
        else:
            pytest.fail("The pending fixture needs a genuinely invalid native link proposal")
    else:
        prepared = finalize_bound_links(bound, [], library=f.run.library)
    prefix = "editorial/zone-valley/"
    projected, audit = writer_packet_projection({**packet, "guide_selection": f.selection.model_dump(mode="json"),
        "prepared_plan": f.plan.model_dump(mode="json"),
        "planned_field_evidence_paths": planned_field_evidence_paths(f.selection, f.plan)},
        library=f.run.library, audit_path=prefix + "guide-draft-3-metadata-audit.json")
    selector = SimpleNamespace(path=prefix + "guide-entry-selection.json", packet={"child_guides": []},
        artifact={"header": {"subject_id": "zone-valley", "created_at": "2026-11-01T00:00:01+00:00"},
            "payload": owner.selection_proposal.model_dump(mode="json")},
        actual_originals=dict(owner.source_records))
    writer = SimpleNamespace(path=prefix + "guide-draft-3.json", packet=projected,
        artifact={"header": {"subject_id": "zone-valley", "created_at": "2026-11-01T00:00:02+00:00"},
            "payload": draft.model_dump(mode="json")},
        actual_originals=dict(owner.source_records))
    # Keep the explicitly synthetic authentication seam, while supplying the
    # exact archived packet/prefix required by historical encoding validation.
    writer.history = [{"role": "user", "content": canonical_bytes(projected).decode()}]
    writer.artifact["history"] = writer.history
    if pending:
        writer.operation_id, writer.artifact_path, writer.payload = "synthetic-pending-writer", writer.path, draft
        writer.artifact["header"].update(schema_version="AuthorDraft.v1", model_operation_id=writer.operation_id)
    phase_rows = {phase.path: phase for phase in (f.phase, selector, writer)}
    for phase in (selector, writer):
        f.save(phase.path, phase.artifact)
    values = {prefix + "guide-entries.json": owner_state(owner.entries),
        prefix + "guide-selection.json": owner.selection.model_dump(mode="json"),
        prefix + "guide-bound-prose-3.json": bound.model_dump(mode="json"),
        prefix + "guide-draft-3-metadata-audit.json": audit,
        "guides/zone-valley/revision-3/prepared-draft.json": prepared.model_dump(mode="json"),
        "guides/zone-valley/revision-3/page.json": prepared.page.model_dump(mode="json"),
        "source-view.json": {"source_view_ref": f.run.library.source_view_ref}}
    for path, value in values.items():
        f.save(path, value)
    f.run.manifest.update(schema_version="research_run.v1", frozen_digest=digest(f.run.manifest["frozen"]))
    (f.run.directory / "run-manifest.json").write_bytes(canonical_bytes(f.run.manifest))
    output_record = output_reference = None
    if pending:
        from pipeline.research.guide_authoring_artifacts import (
            GuideAuthoringArtifactsV1,
            native_producer,
            save_record,
        )
        from pipeline.research.guide_correction_contracts import GuideArtifactBinding
        from pipeline.research.guide_owner_inputs import owner_producer_binding
        from pipeline.research.guide_workflow import save_guide_views

        projections = save_guide_views(f.run, prepared, revision=3, unlinked=True)
        output_record = GuideAuthoringArtifactsV1(page_id="zone-valley", depiction_key="standing", revision_key="3",
            producer=native_producer(f.run, writer), selection=owner_producer_binding(f.run, prefix + "guide-selection.json"),
            plan_proposal=owner_producer_binding(f.run, f.phase.path),
            prepared_plan=owner_producer_binding(f.run, prefix + "prepared-guide-plan.json"),
            draft=owner_producer_binding(f.run, writer.path),
            bound_prose=owner_producer_binding(f.run, prefix + "guide-bound-prose-3.json"),
            saved_output=GuideArtifactBinding.model_validate(projections["saved_output"]), link_state="pending", effective_links=None)
        output_reference = save_record(f.run, output_record, category="authoring-outputs", page_id="zone-valley")
    root = _current_root(f.run)
    parent_ref = root.read("run-manifest.json")[1]
    refs = {path: root.read(path, manifested=True)[1] for path in f.run.manifest["artifacts"] if path.endswith(".json")}
    for phase in phase_rows.values():
        phase.root = root
    bundle = GuideOwnerInputBundle(parent_manifest=parent_ref, page_id="zone-valley", depiction_key="standing",
        basis=owner.basis, entries=owner.entries, selection_proposal=owner.selection_proposal, selection=owner.selection,
        producers=OwnerInputProducers(basis_root_id=root.root_id, entries=refs[prefix + "guide-entries.json"],
            selection_proposal=refs[selector.path], selection=refs[prefix + "guide-selection.json"]),
        initial_source_view=refs["source-view.json"], source_segments=[OwnerSourceSegment(root_id=root.root_id,
            operations=[], start_view=f.run.library.source_view_ref, final_view=f.run.library.source_view_ref)],
        native_phases=[refs[path] for path in phase_rows])
    owner = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=f.run.library,
        records=owner.source_records, by_owner=owner.by_owner, selection_proposal=owner.selection_proposal,
        selection=owner.selection, provenance=bundle, artifact_roots={root.root_id: root.path})
    roles = tuple(GuideCorrectionInputRole(role=name, artifacts=(refs[path],), absence=None) for name, path in (
        ("plan_proposal", f.phase.path), ("prepared_plan", prefix + "prepared-guide-plan.json"),
        ("author_draft", writer.path), ("prepared_draft", "guides/zone-valley/revision-3/prepared-draft.json"),
        ("page", "guides/zone-valley/revision-3/page.json")))
    args = {item.name: None for item in fields(LoadedCorrectionInputs)}
    args.update(parent_run_id=f.run.run_id, basis=owner.basis, entries=owner.entries, library=f.run.library,
        selection=owner.selection, selection_proposal=owner.selection_proposal, child_guides=(),
        page_id="zone-valley", depiction_key="standing", source_seed_path=tmp_path / "seed/capture-input.json",
        artifact_roots=dict(owner.artifact_roots), artifact_roles=roles, bound_prose=bound, prepared_draft=prepared,
        plan_proposal=f.proposal, prepared_plan=f.plan, raw_draft=draft, original_draft_payload=draft.model_dump(mode="json"),
        owner_inputs=owner, provider_index=SimpleNamespace(archives=[]),
        authoring_artifacts=output_record, authoring_reference=output_reference)
    loaded = LoadedCorrectionInputs(**args)
    authenticated = []
    # Explicit authenticated-producer unit seam; all domain finalizers, raw
    # artifact bindings, original bytes, linked page and seals remain real.
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase",
        lambda root, path, **kwargs: phase_rows[path])
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_native_producer",
        lambda root, phase: authenticated.append(phase.path))
    return SimpleNamespace(f=f, loaded=loaded, owner=owner, writer=writer,
        phases=list(phase_rows.values()), authenticated=authenticated)


def test_cold_protected_prose_survives_current_entry_return_with_no_current_selection(tmp_path, monkeypatch):
    f = authored_parent(tmp_path, monkeypatch)
    protected, owner = protected_authoring_inputs(f.loaded, owner=f.owner, phases=f.phases)
    protected.validate(library=f.loaded.library)
    assert protected.raw_draft == f.loaded.raw_draft and protected.prepared_draft == f.loaded.prepared_draft
    assert protected.recipe.author_draft.path.endswith("guide-draft-3.json")
    # A later entry return has no accepted replacement selection/manuscript.
    current = replace(f.loaded, selection=None, selection_proposal=None, raw_draft=None, original_draft_payload=None,
        bound_prose=None, prepared_draft=None, protected_authoring=None)
    owner = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=f.loaded.library,
        records=owner.source_records, by_owner=owner.by_owner, provenance=owner.provenance,
        artifact_roots=owner.artifact_roots)
    retained, current_owner = protected_authoring_inputs(current, owner=owner, phases=f.phases)
    retained.validate(library=f.loaded.library)
    assert current_owner.selection is None and current_owner.selection_proposal is None
    assert retained.selection == f.loaded.selection
    assert retained.original_draft_payload == f.loaded.original_draft_payload
    assert retained.prepared_draft.page_sha256 == f.loaded.prepared_draft.page_sha256
    assert set(current_owner.by_owner["protected_authoring"]) <= current_owner.authorized_original_ids
    assert f.writer.path in f.authenticated


@pytest.mark.parametrize("fault", ["writer_context", "planner_context", "prepared_page", "seal"])
def test_protected_prose_requires_exact_context_whole_page_and_seal(tmp_path, monkeypatch, fault):
    f = authored_parent(tmp_path, monkeypatch)
    if fault == "writer_context":
        # The decoded actual native prefix is authoritative, not the fixture's
        # convenience .packet property. Native authentication is the labeled seam.
        wire = json.loads(f.writer.history[0]["content"])
        wire["brief"] = {"unqualified": "changed assignment"}
        f.writer.history[0]["content"] = canonical_bytes(wire).decode()
        with pytest.raises(ValueError, match="wire packet differs"):
            protected_authoring_inputs(f.loaded, owner=f.owner, phases=f.phases)
    elif fault == "planner_context":
        f.f.phase.packet["allowed_chapter_account_keys"].append("unqualified-account")
        with pytest.raises(ValueError):
            protected_authoring_inputs(f.loaded, owner=f.owner, phases=f.phases)
    elif fault == "prepared_page":
        # A saved wrapper cannot substitute another linked page.
        f.f.save("guides/zone-valley/revision-3/prepared-draft.json", {**f.loaded.prepared_draft.model_dump(mode="json"), "gaps": ["Unverified replacement"]})
        with pytest.raises(ValueError):
            protected_authoring_inputs(f.loaded, owner=f.owner, phases=f.phases)
    else:
        protected, _ = protected_authoring_inputs(f.loaded, owner=f.owner, phases=f.phases)
        protected.raw_draft.page.at_a_glance.text += " Unqualified mutation."
        with pytest.raises(ValueError):
            protected.validate(library=f.loaded.library)


@pytest.mark.parametrize("fault", [None, "protected_hash", "historical_companion", "normalized_child",
    "normalized_extra_proof", "normalized_missing_original", "normalized_child_binding"])
def test_legacy_entry_only_parent_recovers_original_authored_roles_without_another_import(tmp_path, monkeypatch, correction, fault):
    from hashlib import sha256

    from pipeline.research.guide_correction_contracts import (
        GuideArtifactBinding,
        GuideCorrectionRecordBinding,
    )
    from pipeline.research.guide_correction_inputs import _Root

    f = authored_parent(tmp_path / "original", monkeypatch)
    roots = dict(f.owner.artifact_roots)
    old = f.owner.provenance
    normalized = fault is not None and fault.startswith("normalized_")
    if normalized:
        from pipeline.research.guide_entries import resolve_child_metadata

        # Real ordinary import recipe; this empty child catalog still rebuilds
        # the source-selection wrapper. Nonempty original-backed classification
        # has a separate real-reader fixture below.
        f.f.save("editorial/zone-valley/guide-child-metadata.json", {"child_guides": [], "gaps": [], "evidence_ids": []})
        (f.f.run.directory / "run-manifest.json").write_bytes(canonical_bytes(f.f.run.manifest))
        parent = _Root(_current_root(f.f.run).root_id, f.f.run.directory)
        old = old.model_copy(update={"parent_manifest": parent.manifest_binding})
    original_roles = [*f.loaded.artifact_roles,
        GuideCorrectionInputRole(role="entries", artifacts=(old.producers.entries,)),
        GuideCorrectionInputRole(role="selection_proposal", artifacts=(old.producers.selection_proposal,)),
        GuideCorrectionInputRole(role="selection", artifacts=(old.producers.selection,))]
    old_seed = tmp_path / "historical-input-seed"
    old_seed.mkdir()
    seed_data = {"entries": owner_state(old.entries)}
    if normalized:
        seed_data["entries"] = owner_state(resolve_child_metadata([], entries=old.entries, library=f.loaded.library).entries)
        seed_data["child_metadata"] = []
        if fault == "normalized_extra_proof":
            seed_data["entries"]["source_packet"]["child_type_evidence_ids"].append("ev-unrelated")
        elif fault == "normalized_missing_original":
            seed_data["entries"]["source_packet"]["source_records"]["documents"][0]["contexts"][0]["passages"].pop()
        elif fault == "normalized_child_binding":
            seed_data["child_metadata"] = [{"id": "instance-other", "kind": "instance", "name": "Other",
                "wiki_url": "https://warcraft.wiki.gg/wiki/Other", "parent_zone_id": "zone-valley", "instance_type": "dungeon"}]
    if fault == "historical_companion":
        seed_data["entries"]["gaps"].append("Conflicting original companion")
    seed_raw = canonical_bytes(seed_data)
    (old_seed / "semantic-input-roles.json").write_bytes(seed_raw)
    companion = GuideArtifactBinding(root_id="correction-seed", path="semantic-input-roles.json", json_member="entries",
        raw_sha256=sha256(seed_raw).hexdigest(), canonical_payload_sha256=digest(seed_data["entries"]))
    original_roles = [row.model_copy(update={"artifacts": (*row.artifacts, companion)}) if row.role == "entries"
        else row for row in original_roles]
    if normalized:
        child_ref = GuideArtifactBinding(root_id="correction-seed", path="semantic-input-roles.json", json_member="child_metadata",
            raw_sha256=sha256(seed_raw).hexdigest(), canonical_payload_sha256=digest(seed_data["child_metadata"]))
        original_roles.append(GuideCorrectionInputRole(role="child_metadata", artifacts=(child_ref,)))
    child_root = tmp_path / "research-codex-entry-only-parent"
    frozen = {"run_id": child_root.name}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": {}}

    def save(path, value):
        target = child_root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = canonical_bytes(value)
        target.write_bytes(raw)
        manifest["artifacts"][path] = sha256(raw).hexdigest()
        return GuideArtifactBinding(root_id="current-entry", path=path, raw_sha256=sha256(raw).hexdigest(),
            canonical_payload_sha256=digest(value))

    request = correction[0].model_copy(update={"page_id": "zone-valley", "depiction_key": "standing",
        "parent_manifest": old.parent_manifest, "parent_run_id": f.loaded.parent_run_id,
        "parent_page_sha256": f.loaded.prepared_draft.page_sha256, "inputs": tuple(original_roles),
        "execution": correction[0].execution.model_copy(update={"child_run_id": child_root.name}),
        "preserved_records": (GuideCorrectionRecordBinding(target_key="zone-valley", field_name="retained_author_payload",
            canonical_sha256=digest("changed") if fault == "protected_hash" else digest(f.loaded.original_draft_payload)),)})
    save("correction/request.json", request.model_dump(mode="json"))
    entries_ref = save("editorial/zone-valley/guide-entries.json", owner_state(old.entries))
    state = GuideOwnerInputState.model_validate_json(canonical_bytes({
        **old.model_dump(mode="json", exclude={"schema_version", "parent_manifest"}),
        "selection": None, "selection_proposal": None, "frozen_digest": manifest["frozen_digest"],
        "producer_root_id": "current-entry", "artifact_roots": {**{k: str(v) for k, v in roots.items()},
            "correction-seed": str(old_seed)},
        "producers": old.producers.model_copy(update={"entries": entries_ref, "selection": None,
            "selection_proposal": None}).model_dump(mode="json")}))
    state_path = "editorial/zone-valley/owner-inputs/accepted.json"
    save(state_path, state.model_dump(mode="json"))
    manifest["guide_owner_input_states"] = {"zone-valley": state_path}
    (child_root / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    current_root = _Root("current-entry", child_root)
    roots.update({"current-entry": child_root, "correction-seed": tmp_path / "NEW-import-seed"})
    provenance = old.model_copy(update={"parent_manifest": current_root.manifest_binding, "entries": old.entries,
        "selection": None, "selection_proposal": None, "producers": state.producers})
    owner = _verified_owner_inputs(basis=f.owner.basis, entries=f.owner.entries, library=f.loaded.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner, provenance=provenance, artifact_roots=roots)
    loaded = replace(f.loaded, parent_root=child_root, parent_run_id=child_root.name,
        parent_manifest=current_root.manifest_binding, artifact_roots=roots, artifact_roles=(),
        selection=None, selection_proposal=None, raw_draft=None, original_draft_payload=None,
        bound_prose=None, prepared_draft=None, source_seed_path=tmp_path / "NEW-import-seed/capture-input.json")
    if fault not in {None, "normalized_child"}:
        with pytest.raises(ValueError):
            protected_authoring_inputs(loaded, owner=owner, phases=f.phases)
    else:
        protected, current = protected_authoring_inputs(loaded, owner=owner, phases=f.phases)
        protected.validate(library=loaded.library)
        assert current.selection is None and protected.selection == f.loaded.selection
        assert protected.original_draft_payload == f.loaded.original_draft_payload
        assert protected.prepared_draft.page_sha256 == request.parent_page_sha256
        assert current.artifact_roots["correction-seed"] != old_seed
        assert any("protected-authoring/" in row.path for row in current.provenance.immutable_inputs)
        assert owner_state(protected.recipe.owner.entries) == owner_state(old.entries)


def test_protected_plan_uses_requalified_guide_boundary_not_lossy_saved_base_type(tmp_path, monkeypatch):
    from pipeline.research.guide_models import GuideBoundaryCheckPayload

    f = authored_parent(tmp_path, monkeypatch)
    boundary = GuideBoundaryCheckPayload.model_validate(f.loaded.basis.boundary.model_dump(mode="json"))
    actual_basis = replace(f.loaded.basis, boundary=boundary)
    # This is the actual archive shape: dataclass persistence serializes the
    # base annotation without this guide-only field; ordinary admission has
    # requalified its richer owning summary before reaching this helper.
    assert "question_scope_decisions" not in owner_state(actual_basis)["boundary"]
    assert boundary.model_dump(mode="json")["question_scope_decisions"] == []
    f.f.phase.packet["independent_boundary"] = boundary.model_dump(mode="json")
    current = _verified_owner_inputs(basis=actual_basis, entries=f.owner.entries, library=f.loaded.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner, selection=f.owner.selection,
        selection_proposal=f.owner.selection_proposal, provenance=f.owner.provenance,
        artifact_roots=f.owner.artifact_roots)
    protected, _ = protected_authoring_inputs(replace(f.loaded, basis=actual_basis), owner=current, phases=f.phases)
    protected.validate(library=f.loaded.library)
    assert protected.owner_inputs.basis.boundary == boundary
    assert protected.raw_draft == f.loaded.raw_draft


@pytest.mark.parametrize("change", [None, "scope_mutation", "owner_seal"])
def test_nonempty_qualified_guide_scope_survives_lossy_state_and_remains_guarded(tmp_path, change):
    from pydantic import TypeAdapter
    from test_guide_authoring_owner_binding import qualified_arguments
    from test_guide_question_scope import research, scoped_boundary

    from pipeline.research.guide_owner_inputs import _qualified_basis_frame, authoring_basis_frame
    from pipeline.research.guide_research import GuideBasis

    library, basis, _, _, old_owner, _ = qualified_arguments(tmp_path)
    eid = next(iter(old_owner.source_records))
    checked = scoped_boundary(research(eid), eid)
    qualified = replace(basis, boundary=checked)
    serialized = TypeAdapter(GuideBasis).validate_json(canonical_bytes(owner_state(qualified)))
    assert "question_scope_decisions" not in serialized.boundary.model_dump(mode="json")
    restored = _qualified_basis_frame(serialized, qualified)
    assert restored.boundary.question_scope_decisions == checked.question_scope_decisions
    assert authoring_basis_frame(restored)["boundary"]["question_scope_decisions"]
    assert owner_state(restored) == owner_state(serialized)  # Historical hash domain is untouched.
    if change == "scope_mutation":
        changed = replace(restored, boundary=restored.boundary.model_copy(deep=True))
        changed.boundary.question_scope_decisions[0].excluded_precision = "An unqualified different exclusion"
        with pytest.raises(ValueError, match="qualified owning boundary"):
            _qualified_basis_frame(changed, qualified)
    elif change == "owner_seal":
        # Explicit already-qualified owner fixture; this test exercises the
        # private seal, not independent source-judgment entailment.
        owner = _verified_owner_inputs(basis=qualified, entries=old_owner.entries, library=library,
            records=old_owner.source_records, by_owner=old_owner.by_owner)
        owner.validate()
        owner.basis.boundary.question_scope_decisions[0].reason += " Unqualified mutation."
        with pytest.raises(ValueError, match="changed after qualification"):
            owner.validate()
