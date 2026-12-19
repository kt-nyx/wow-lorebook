"""Only a sealed, manifested accepted owner may advance to its next stage."""
import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_owner_inputs import verified_fixture

from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideCorrectionInputRole,
    GuideDecisionSuccessor,
)
from pipeline.research.guide_correction_cycle import (
    qualify_accepted_entry_checkpoint,
    validate_checkpoint_advance_scope,
)
from pipeline.research.guide_owner_inputs import (
    GuideOwnerInputState,
    OwnerInputProducers,
    OwnerSourceSegment,
    _verified_owner_inputs,
    owner_state,
)
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, correction, *, dual_entries=False, conflict=False, ambiguous=False, supplied_owner=None, depiction="opening",
            child_normalized=False, reordered_sets=False, child_fault=False):
    data, cap, _ = verified_fixture(tmp_path / "qualified-input")
    cap = supplied_owner or cap
    if reordered_sets:
        row = next(iter(cap.source_records.values()))
        extra = cap.library.read(row["document_id"], selection="block:" + str(row["block_index"]),
            start=row["start"] + 1, max_chars=row["end"] - row["start"] - 1)["units"][0]
        entries = replace(cap.entries, offered_evidence_ids=cap.entries.offered_evidence_ids | {extra["evidence_id"]})
        cap = _verified_owner_inputs(basis=cap.basis, entries=entries, library=cap.library,
            records={**cap.source_records, extra["evidence_id"]: extra},
            by_owner={**cap.by_owner, "entries": {*cap.by_owner["entries"], extra["evidence_id"]}})
    root = tmp_path / "research-codex-unit-accepted-parent"
    root.mkdir()
    page = cap.basis.metadata.id
    request = correction[0].model_copy(update={"page_id": page, "depiction_key": depiction,
        "execution": correction[0].execution.model_copy(update={"child_run_id": "research-codex-unit-accepted-parent", "output_path": str(root)})})
    frozen = {"run_id": request.execution.child_run_id, "campaign_id": request.execution.campaign_id}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": {}}

    def save(path, value):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(canonical_bytes(value))
        raw = sha256(target.read_bytes()).hexdigest()
        manifest["artifacts"][path] = raw
        return GuideArtifactBinding(root_id="accepted-parent", path=path, raw_sha256=raw, canonical_payload_sha256=digest(value))

    entries_ref = save(f"editorial/{page}/guide-entries.json", owner_state(cap.entries))
    entry_bindings = (entries_ref,)
    historical_roots = {}
    if child_normalized:
        from pipeline.research.guide_correction_inputs import _Root

        original = tmp_path / "research-codex-original-normal"
        original_path = f"editorial/{page}/guide-child-metadata.json"
        target = original / original_path
        target.parent.mkdir(parents=True)
        target.write_bytes(canonical_bytes({"child_guides": [], "gaps": [], "evidence_ids": []}))
        old_frozen = {"run_id": original.name}
        old_manifest = {"schema_version": "research_run.v1", "frozen": old_frozen, "frozen_digest": digest(old_frozen),
            "artifacts": {original_path: sha256(target.read_bytes()).hexdigest()}}
        (original / "run-manifest.json").write_bytes(canonical_bytes(old_manifest))
        old_root = _Root("original-normal", original)
        request = request.model_copy(update={"parent_manifest": old_root.manifest_binding, "parent_run_id": original.name})
        historical_roots[old_root.root_id] = str(original)
    if dual_entries:
        old_seed = tmp_path / "old-source-seed"
        old_seed.mkdir()
        normalized = {"entries": {**owner_state(cap.entries), **({"gaps": ["conflicting companion"]} if conflict else {})}}
        if reordered_sets:
            for key in ("offered_evidence_ids", "offered_documents"):
                normalized["entries"][key].reverse()
            assert digest(normalized["entries"]) != digest(owner_state(cap.entries))
        if child_normalized:
            from pipeline.research.guide_entries import resolve_child_metadata

            normalized["entries"] = owner_state(resolve_child_metadata([], entries=cap.entries, library=cap.library).entries)
            normalized["child_metadata"] = [] if not child_fault else [{"id": "instance-other", "kind": "instance",
                "name": "Other", "wiki_url": "https://warcraft.wiki.gg/wiki/Other", "parent_zone_id": page,
                "instance_type": "dungeon"}]
        raw = canonical_bytes(normalized)
        (old_seed / "semantic-input-roles.json").write_bytes(raw)
        companion = GuideArtifactBinding(root_id="correction-seed", path="semantic-input-roles.json", json_member="entries",
            raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=digest(normalized["entries"]))
        entry_bindings += (companion,)
        historical_roots["correction-seed"] = str(old_seed)
        if child_normalized:
            child_ref = GuideArtifactBinding(root_id="correction-seed", path="semantic-input-roles.json", json_member="child_metadata",
                raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=digest(normalized["child_metadata"]))
            request = request.model_copy(update={"inputs": tuple(row for row in request.inputs if row.role != "child_metadata")
                + (GuideCorrectionInputRole(role="child_metadata", artifacts=(child_ref,)),)})
    if ambiguous:
        entry_bindings += (save("second-whole-entries.json", owner_state(cap.entries)),)
    request = request.model_copy(update={"inputs": tuple(row.model_copy(update={"artifacts": entry_bindings})
        if row.role == "entries" else row for row in request.inputs)})
    initial = save("source-view.json", {"source_view_ref": "1" * 64})
    state = GuideOwnerInputState(page_id=page, depiction_key=depiction, basis=cap.basis, entries=cap.entries,
        producers=OwnerInputProducers(basis_root_id="accepted-parent", entries=entries_ref), initial_source_view=initial,
        source_segments=[OwnerSourceSegment(root_id="accepted-parent", operations=[], start_view="1" * 64, final_view="1" * 64)],
        frozen_digest=manifest["frozen_digest"], producer_root_id="accepted-parent", artifact_roots=historical_roots)
    selected = f"editorial/{page}/owner-inputs/{digest(state.model_dump(mode='json'))}.json"
    state_ref = save(selected, state.model_dump(mode="json"))
    manifest["guide_owner_input_states"] = {page: selected}
    save("correction/request.json", request.model_dump(mode="json"))
    # The source/domain capability above is the explicitly prequalified unit
    # fixture. These local receipts test only the checkpoint admission seam.
    successor = GuideDecisionSuccessor(request_sha256=digest(request.model_dump(mode="json")),
        import_specification_sha256=digest("unit-import"), parent_run_id=request.parent_run_id,
        correction_root_run_id=request.correction_root_run_id, child_run_id=request.execution.child_run_id,
        page_id=page, owner="entries", kind=request.kind, owner_decision="accepted", selected_result="successor",
        changes=(), preserved_records=request.preserved_records, source_additions=(), reuse_receipts=(), output_artifacts=(),
        checks=tuple({"check": key, "status": value, "artifact": save("correction/checks/" + key + ".json",
            {"schema_version": "guide_correction_check.v1", "check": key, "status": value,
                "request_sha256": digest(request.model_dump(mode="json"))}) if value != "stopped" else None} for key, value in (
            ("owner_validation", "passed"), ("source_qualification", "passed"), ("map_qualification", "failed"),
            ("selection_finalization", "stopped"))), prose_changed=False, binding_only_revalidation=False)
    save("correction/successor.json", successor.model_dump(mode="json"))
    save(f"editorial/{page}/correction-entry-owner-check.json", {"schema_version": "entry_correction_owner_check.v1",
        "request_sha256": successor.request_sha256, "changes": [], "full_quest_keys": sorted(q.key for q in cap.entries.quests)})
    raw = canonical_bytes(manifest)
    (root / "run-manifest.json").write_bytes(raw)
    parent = GuideArtifactBinding(root_id="accepted-parent", path="run-manifest.json", raw_sha256=sha256(raw).hexdigest(),
        canonical_payload_sha256=digest(manifest))
    loaded = SimpleNamespace(owner_inputs=cap, parent_root=root, parent_manifest=parent, parent_run_id=request.execution.child_run_id,
        page_id=page, depiction_key=depiction, entries=cap.entries, source_bindings=request.sources.model_copy(update={
            "reader_view_sha256": cap.library.view_digest}), artifact_roots={"accepted-parent": root})
    if dual_entries:
        current_seed = tmp_path / "new-source-seed"
        current_seed.mkdir()
        (current_seed / "semantic-input-roles.json").write_bytes(canonical_bytes({"entries": "different current input"}))
        loaded.artifact_roots["correction-seed"] = current_seed
    return SimpleNamespace(loaded=loaded, request=request, state_ref=state_ref, root=root, cap=cap, manifest=manifest, save=save)


def test_accepted_entry_advances_despite_map_gap_without_claiming_guide_complete(tmp_path, correction):
    f = fixture(tmp_path, correction)
    token = qualify_accepted_entry_checkpoint(f.loaded)
    token.validate()
    assert token.checks["owner_validation"] == token.checks["source_qualification"] == "passed"
    assert token.checks["map_qualification"] == "failed"
    assert token.checks["selection_finalization"] == "stopped"
    assert token.owner_inputs is f.cap


def test_dual_entry_bindings_use_owning_artifact_and_exact_historical_companion(tmp_path, correction):
    f = fixture(tmp_path, correction, dual_entries=True)
    token = qualify_accepted_entry_checkpoint(f.loaded)
    assert token.selection_predecessor_bindings["entries"].json_member is None
    assert token.selection_predecessor_bindings["entries"].path.endswith("/guide-entries.json")
    # The live import namespace keeps its own seed, rather than adopting the
    # old request's seed merely to resolve a normalized predecessor companion.
    assert token.artifact_roots["correction-seed"] == f.loaded.artifact_roots["correction-seed"]


@pytest.mark.parametrize("mode", ["set-order", "child-normalized", "wrong-child"])
def test_checkpoint_shares_original_entry_preparation_with_protected_recovery(tmp_path, correction, mode):
    f = fixture(tmp_path, correction, dual_entries=True, child_normalized=mode != "set-order",
        reordered_sets=mode == "set-order", child_fault=mode == "wrong-child")
    if mode == "wrong-child":
        with pytest.raises(ValueError, match="predecessor_conflict"):
            qualify_accepted_entry_checkpoint(f.loaded)
        return
    token = qualify_accepted_entry_checkpoint(f.loaded)
    reference = token.selection_predecessor_bindings["entries"]
    assert reference.json_member is None and reference.path.endswith("guide-entries.json")
    assert owner_state(f.cap.entries) == json.loads((f.root / reference.path).read_bytes())
    assert token.artifact_roots["correction-seed"] == f.loaded.artifact_roots["correction-seed"]


@pytest.mark.parametrize("fault", ["conflict", "ambiguous"])
def test_predecessor_entry_companions_cannot_conflict_or_hide_multiple_owners(tmp_path, correction, fault):
    f = fixture(tmp_path, correction, dual_entries=True, **{fault: True})
    with pytest.raises(ValueError, match="predecessor_(conflict|ambiguous)"):
        qualify_accepted_entry_checkpoint(f.loaded)


@pytest.mark.parametrize("fault", ["declaration-only", "foreign-page", "state-drift", "failed-owner", "failed-source"])
def test_checkpoint_requires_real_qualified_owner_and_exact_accepted_receipts(tmp_path, correction, fault):
    f = fixture(tmp_path, correction)
    if fault == "declaration-only":
        f.loaded.owner_inputs = None
    elif fault == "foreign-page":
        f.loaded.page_id = "other-guide"
    elif fault == "state-drift":
        f.loaded.entries = replace(f.cap.entries, gaps=("new unqualified gap",))
    else:
        value = json.loads((f.root / "correction/successor.json").read_bytes())
        name = "owner_validation" if fault == "failed-owner" else "source_qualification"
        next(row for row in value["checks"] if row["check"] == name)["status"] = "failed"
        f.save("correction/successor.json", value)
        (f.root / "run-manifest.json").write_bytes(canonical_bytes(f.manifest))
    with pytest.raises(ValueError):
        qualify_accepted_entry_checkpoint(f.loaded)


def test_advance_scope_rebinds_only_verified_state_and_retains_immutable_authority(tmp_path, correction):
    from pipeline.research.guide_decision_context import entry_question_state

    f = fixture(tmp_path, correction)
    token = qualify_accepted_entry_checkpoint(f.loaded)
    revisions = {q.key: digest(q.model_dump(mode="json")) for q in entry_question_state(f.cap.entries).effective_questions}
    prior = f.request.model_copy(update={"question_revisions": revisions})
    current = prior.model_copy(update={"parent_run_id": f.loaded.parent_run_id, "parent_manifest": f.loaded.parent_manifest,
        "sources": f.loaded.source_bindings})
    validate_checkpoint_advance_scope(prior, current, token)
    for updated in (current.model_copy(update={"affected_keys": (*current.affected_keys, "another-story")}),
            current.model_copy(update={"preserved_records": ()}),
            current.model_copy(update={"justification": current.justification.model_copy(update={"explanation": "A different intent"})})):
        with pytest.raises(ValueError):
            validate_checkpoint_advance_scope(prior, updated, token)


@pytest.mark.parametrize("fault", [None, "stale", "altered", "missing", "extra", "named", "owner-substitution"])
def test_advance_scope_starts_from_the_whole_accepted_current_question_index(tmp_path, correction, fault):
    from pipeline.research.guide_decision_context import entry_question_state

    f = fixture(tmp_path, correction)
    token = qualify_accepted_entry_checkpoint(f.loaded)
    questions = entry_question_state(token.owner_inputs.entries).effective_questions
    question = questions[0]
    revisions = {q.key: digest(q.model_dump(mode="json")) for q in questions}
    earlier = question.model_copy(update={"next_discriminating_source_or_null": "An earlier owner's source request."})
    prior_revisions = {**revisions, question.key: digest(earlier.model_dump(mode="json"))}
    assert prior_revisions != revisions
    prior = f.request.model_copy(update={"question_revisions": prior_revisions})
    if fault == "named":
        prior = prior.model_copy(update={"affected_keys": (*prior.affected_keys, question.key)})
    current = prior.model_copy(update={"parent_run_id": f.loaded.parent_run_id, "parent_manifest": f.loaded.parent_manifest,
        "sources": f.loaded.source_bindings, "question_revisions": revisions})
    if fault in {"stale", "named"}:
        current = current.model_copy(update={"question_revisions": prior_revisions})
    elif fault == "altered":
        current = current.model_copy(update={"question_revisions": {**revisions, question.key: digest("unaccepted assessment")}})
    elif fault == "missing":
        current = current.model_copy(update={"question_revisions": {key: value for key, value in revisions.items() if key != question.key}})
    elif fault == "extra":
        current = current.model_copy(update={"question_revisions": {**revisions, "foreign-question": digest("foreign")}})
    elif fault == "owner-substitution":
        substituted = _verified_owner_inputs(basis=f.cap.basis, entries=replace(f.cap.entries,
            source_questions=tuple(earlier if q.key == question.key else q for q in f.cap.entries.source_questions)),
            library=f.cap.library, records=f.cap.source_records, by_owner=f.cap.by_owner)
        substituted.validate()
        assert substituted.snapshot_sha256 != f.cap.snapshot_sha256
        token = replace(token, owner_inputs=substituted)
        current = current.model_copy(update={"question_revisions": prior_revisions})
    if fault is None:
        validate_checkpoint_advance_scope(prior, current, token)
        assert current.affected_keys == prior.affected_keys and current.allowed_mutations == prior.allowed_mutations
        assert current.preserved_records == prior.preserved_records
    else:
        with pytest.raises(ValueError, match="checkpoint_changed|protected_question_changed"):
            validate_checkpoint_advance_scope(prior, current, token)


def test_checkpoint_capability_cannot_be_forged_or_change_map_status(tmp_path, correction):
    f = fixture(tmp_path, correction)
    token = qualify_accepted_entry_checkpoint(f.loaded)
    with pytest.raises(ValueError, match="checkpoint_changed"):
        replace(token, _capability=object()).validate()
    token.checks["map_qualification"] = "passed"
    with pytest.raises(ValueError, match="checkpoint_changed"):
        token.validate()


def test_coordinator_starts_at_unfinished_selection_without_fresh_entry_work(tmp_path, correction, monkeypatch):
    from pipeline.research.guide_corrections import _execute_child

    f = fixture(tmp_path, correction)
    token = qualify_accepted_entry_checkpoint(f.loaded)
    f.loaded.basis, f.loaded.owner_inputs = f.cap.basis, f.cap
    f.loaded.artifact_roles, f.loaded.import_sha256 = f.request.inputs, digest("unit-import")
    f.loaded.selection_proposal = None
    f.loaded.child_guides = ()
    saved = {}
    # Dispatch-only state fixture: exact retained wire bytes and persistence
    # are exercised separately with real declared producer bindings.
    monkeypatch.setattr("pipeline.research.guide_corrections._entry_return_payload",
        lambda entries, **_kwargs: owner_state(entries))
    run = SimpleNamespace(run_id="research-codex-unit-next", directory=tmp_path / "next", library=f.cap.library,
        manifest={"frozen_digest": digest("unit-next"), "frozen": {"guide_correction_lineage": {}}},
        config=SimpleNamespace(targeted_research_turns=3), state=SimpleNamespace(transition=lambda state: None),
        save=lambda path, value: saved.setdefault(path, value))
    admission = SimpleNamespace(request_sha256=digest(f.request.model_dump(mode="json")),
        import_specification_sha256=digest("unit-import-spec"), parent_records=())

    class ReachedSelection(BaseException):
        pass

    def reject_entry(*args, **kwargs):
        raise AssertionError("Accepted entry owner must not execute again")

    def selection(*args, **kwargs):
        assert kwargs["owner_inputs"] is f.cap
        assert kwargs["selection_predecessor"].proposal == token.selection_predecessor_bindings["selection_proposal"]
        assert saved["correction/retained-entry-owner.json"]["fresh_native_entry"] is False
        assert saved["correction/retained-entry-owner.json"]["checks"]["map_qualification"] == "failed"
        raise ReachedSelection()

    monkeypatch.setattr("pipeline.research.guide_corrections.run_entry_correction", reject_entry)
    monkeypatch.setattr("pipeline.research.guide_corrections.selection_phase", selection)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", lambda *args, **kwargs: None)
    with pytest.raises(ReachedSelection):
        _execute_child(run, f.loaded, f.request, admission, accepted_checkpoint=token)
    assert "editorial/" + f.loaded.page_id + "/guide-entries.json" in saved


def generic_fixture(tmp_path, correction):
    """A service-completed owner without the optional dedicated owner audit."""
    f = fixture(tmp_path, correction)
    audit = f"editorial/{f.loaded.page_id}/correction-entry-owner-check.json"
    f.manifest["artifacts"].pop(audit)
    (f.root / audit).unlink()
    successor = json.loads((f.root / "correction/successor.json").read_bytes())
    for row in successor["checks"]:
        if row["status"] in {"passed", "failed"}:
            value = {"schema_version":"guide_correction_check.v1","check":row["check"],"status":row["status"],
                "request_sha256":successor["request_sha256"],"owning_result":"accepted"}
            row["artifact"] = f.save("correction/checks/"+row["check"]+".json",value).model_dump(mode="json")
    f.save("correction/successor.json",successor)
    return f


def refresh_manifest(f):
    raw = canonical_bytes(f.manifest)
    (f.root / "run-manifest.json").write_bytes(raw)
    f.loaded.parent_manifest = f.loaded.parent_manifest.model_copy(update={"raw_sha256":sha256(raw).hexdigest(),
        "canonical_payload_sha256":digest(f.manifest)})


def test_generic_service_receipt_is_the_actual_owner_checkpoint(tmp_path, correction):
    f=generic_fixture(tmp_path,correction)
    refresh_manifest(f)
    token=qualify_accepted_entry_checkpoint(f.loaded)
    assert token.owner_check.path=="correction/checks/owner_validation.json"
    token.validate()


@pytest.mark.parametrize("fault", ["rejected", "foreign-root", "missing-source", "bad-dedicated", "unmanifested-audit", "changed-original"])
def test_generic_receipt_never_replaces_missing_acceptance_or_bad_present_audit(tmp_path, correction, fault):
    f=generic_fixture(tmp_path,correction)
    successor=json.loads((f.root/"correction/successor.json").read_bytes())
    if fault in {"bad-dedicated", "unmanifested-audit"}:
        audit=f"editorial/{f.loaded.page_id}/correction-entry-owner-check.json"
        f.save(audit,{"schema_version":"invalid"})
        if fault=="unmanifested-audit":
            f.manifest["artifacts"].pop(audit)
    elif fault=="changed-original":
        old=json.loads((f.root/f"editorial/{f.loaded.page_id}/guide-entries.json").read_bytes())
        old["gaps"]=["Unaccepted historical edit"]
        ref=f.save(f"editorial/{f.loaded.page_id}/guide-entries.json",old)
        request=f.request.model_copy(update={"inputs":tuple(row.model_copy(update={"artifacts":(ref,)}) if row.role=="entries" else row for row in f.request.inputs)})
        f.save("correction/request.json",request.model_dump(mode="json"))
        successor["request_sha256"]=digest(request.model_dump(mode="json"))
        for row in successor["checks"]:
            if row["artifact"]:
                value=json.loads((f.root/row["artifact"]["path"]).read_bytes())
                value["request_sha256"]=successor["request_sha256"]
                row["artifact"]=f.save(row["artifact"]["path"],value).model_dump(mode="json")
    else:
        row=next(row for row in successor["checks"] if row["check"]==("source_qualification" if fault=="missing-source" else "owner_validation"))
        if fault=="foreign-root":
            row["artifact"]["root_id"]="unselected-foreign-root"
        elif fault=="missing-source":
            row["status"]="missing"
            row["artifact"]=None
        else:
            value=json.loads((f.root/row["artifact"]["path"]).read_bytes())
            value["owning_result"]="rejected"
            row["artifact"]=f.save(row["artifact"]["path"],value).model_dump(mode="json")
    f.save("correction/successor.json",successor)
    refresh_manifest(f)
    with pytest.raises(ValueError):
        qualify_accepted_entry_checkpoint(f.loaded)
