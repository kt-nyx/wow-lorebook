"""A retained entry chain and real planning seal identify unfinished writing."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_entry_checkpoint import fixture as entry_fixture
from test_guide_planning_inputs import fixture as planning_fixture
from test_guide_planning_inputs import token_for

from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideDecisionSuccessor,
)
from pipeline.research.guide_correction_cycle import qualify_accepted_entry_checkpoint
from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.guide_owner_inputs import (
    GuideOwnerInputState,
    _verified_owner_inputs,
    owner_state,
)
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, correction, monkeypatch):
    planned = planning_fixture(tmp_path / "planning", monkeypatch)
    planning = token_for(planned)
    owner = planning.owner_inputs
    before_selection = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=owner.library,
        records=owner.source_records, by_owner=owner.by_owner)
    first = entry_fixture(tmp_path / "entry", correction, supplied_owner=before_selection, depiction="standing")
    old_root = _Root(first.loaded.parent_manifest.root_id, first.root)
    root = tmp_path / "research-codex-unit-selected-parent"
    request = first.request.model_copy(update={"parent_run_id": first.loaded.parent_run_id,
        "parent_manifest": first.loaded.parent_manifest,
        "execution": first.request.execution.model_copy(update={"child_run_id": root.name, "output_path": str(root)})})
    frozen = {"run_id": root.name, "campaign_id": request.execution.campaign_id}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": {}}

    def save(path, value):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = canonical_bytes(value)
        target.write_bytes(raw)
        manifest["artifacts"][path] = sha256(raw).hexdigest()
        return GuideArtifactBinding(root_id="selected-parent", path=path, raw_sha256=sha256(raw).hexdigest(),
            canonical_payload_sha256=digest(value))

    save("correction/request.json", request.model_dump(mode="json"))
    entries = save("editorial/zone-valley/guide-entries.json", owner_state(owner.entries))
    state = GuideOwnerInputState.model_validate_json((first.root / first.state_ref.path).read_bytes())
    state = state.model_copy(update={"selection": owner.selection, "selection_proposal": owner.selection_proposal,
        "producer_root_id": "selected-parent", "frozen_digest": manifest["frozen_digest"],
        "producers": state.producers.model_copy(update={"entries": entries})})
    state_path = "editorial/zone-valley/owner-inputs/selected.json"
    save(state_path, state.model_dump(mode="json"))
    manifest["guide_owner_input_states"] = {"zone-valley": state_path}
    old_successor, old_successor_ref = old_root.read("correction/successor.json", manifested=True)
    old_owner = old_root.read("editorial/zone-valley/correction-entry-owner-check.json", manifested=True)[1]
    receipt = {"schema_version": "retained_entry_owner.v1", "request_sha256": digest(request.model_dump(mode="json")),
        "next_stage": "selection", "fresh_native_entry": False,
        "accepted_checkpoint": first.state_ref.model_dump(mode="json"),
        "accepted_successor": old_successor_ref.model_dump(mode="json"), "original_owner_check": old_owner.model_dump(mode="json"),
        "entries_sha256": digest(owner_state(owner.entries)),
        "checks": {row["check"]: row["status"] for row in old_successor["checks"]}}
    save("correction/retained-entry-owner.json", receipt)
    selection_check = save("correction/checks/selection_finalization.json", {"schema_version": "guide_correction_check.v1",
        "check": "selection_finalization", "status": "passed", "request_sha256": digest(request.model_dump(mode="json"))})
    old_typed_successor = GuideDecisionSuccessor.model_validate_json(canonical_bytes(old_successor))
    successor = old_typed_successor.model_copy(update={
        "request_sha256": digest(request.model_dump(mode="json")), "parent_run_id": request.parent_run_id,
        "child_run_id": root.name, "checks": tuple(row.model_copy(update={"status": "passed", "artifact": selection_check})
            if row.check == "selection_finalization" else row for row in old_typed_successor.checks)})
    save("correction/successor.json", successor.model_dump(mode="json"))
    (root / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    selected_root = _Root("selected-parent", root)
    loaded = SimpleNamespace(owner_inputs=owner, parent_root=root, parent_manifest=selected_root.manifest_binding,
        parent_run_id=root.name, page_id="zone-valley", depiction_key="standing", entries=owner.entries,
        selection=owner.selection, selection_proposal=owner.selection_proposal,
        plan_proposal=planning.proposal, prepared_plan=planning.plan,
        raw_draft=None, bound_prose=None, prepared_draft=None, source_bindings=first.loaded.source_bindings,
        artifact_roots={**owner.artifact_roots, "accepted-parent": first.root, "selected-parent": root})
    # The planning seal is the separately exercised current/native factory unit
    # above. This seam tests checkpoint receipt chaining and stage dispatch only.
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.qualified_loaded_planning_inputs", lambda _loaded: planning)
    return SimpleNamespace(loaded=loaded, planning=planning, first=first, request=request, manifest=manifest, root=root, save=save)


def test_writing_checkpoint_accepts_exact_retained_entry_chain_and_preserves_map_gap(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    checkpoint = qualify_accepted_entry_checkpoint(f.loaded)
    checkpoint.validate()
    assert checkpoint.next_stage == "writing" and checkpoint.planning_inputs is f.planning
    assert checkpoint.owner_check.path == "correction/retained-entry-owner.json"
    assert checkpoint.checks["map_qualification"] == "failed"
    assert checkpoint.selection_predecessor_bindings == {}


@pytest.mark.parametrize("change", ["receipt", "owner", "selection", "manuscript", "plan"])
def test_writing_checkpoint_does_not_infer_acceptance_from_saved_declarations(tmp_path, correction, monkeypatch, change):
    f = fixture(tmp_path, correction, monkeypatch)
    if change in {"receipt", "owner"}:
        value = json.loads((f.root / "correction/retained-entry-owner.json").read_bytes())
        if change == "receipt":
            value["entries_sha256"] = "a" * 64
        else:
            value["original_owner_check"]["raw_sha256"] = "a" * 64
        f.save("correction/retained-entry-owner.json", value)
    elif change == "selection":
        value = json.loads((f.root / "correction/successor.json").read_bytes())
        next(row for row in value["checks"] if row["check"] == "selection_finalization")["status"] = "stopped"
        f.save("correction/successor.json", value)
    elif change == "manuscript":
        f.loaded.raw_draft = object()
    else:
        f.planning.plan.gaps.append("changed unqualified plan")
    (f.root / "run-manifest.json").write_bytes(canonical_bytes(f.manifest))
    f.loaded.parent_manifest = _Root("selected-parent", f.root).manifest_binding
    with pytest.raises(ValueError):
        qualify_accepted_entry_checkpoint(f.loaded)


def test_coordinator_forwards_accepted_plan_without_entry_or_selection_calls(tmp_path, correction, monkeypatch):
    from pipeline.research.guide_corrections import _execute_child

    f = fixture(tmp_path, correction, monkeypatch)
    checkpoint = qualify_accepted_entry_checkpoint(f.loaded)
    f.loaded.basis, f.loaded.import_sha256 = checkpoint.owner_inputs.basis, digest("unit-import")
    f.loaded.child_guides, f.loaded.artifact_roles = (), f.request.inputs
    saved = {}
    # This dispatch-only fixture deliberately has no archived producer recipe.
    # Exact wire copying and real persistence have separate focused coverage.
    monkeypatch.setattr("pipeline.research.guide_corrections._entry_return_payload",
        lambda entries, **_kwargs: owner_state(entries))
    run = SimpleNamespace(run_id="research-codex-unit-next-writer", library=checkpoint.owner_inputs.library,
        directory=tmp_path / "next", config=SimpleNamespace(targeted_research_turns=3),
        manifest={"frozen_digest": digest("unit-next"), "frozen": {"guide_correction_lineage": {}}},
        state=SimpleNamespace(transition=lambda _state: None), save=lambda path, value: saved.setdefault(path, value))
    admission = SimpleNamespace(request_sha256=digest(f.request.model_dump(mode="json")),
        import_specification_sha256=digest("unit-import"), parent_records=())

    class ReachedAuthoring(BaseException):
        pass

    def reject(*_args, **_kwargs):
        raise AssertionError("Completed entry and selection must not execute again")

    def authored(_run, _inputs, **kwargs):
        assert kwargs["planning_inputs"] is f.planning
        assert kwargs["selection"] == checkpoint.owner_inputs.selection
        assert saved["correction/retained-guide-plan.json"]["fresh_native_plan"] is False
        assert saved["correction/retained-entry-owner.json"]["next_stage"] == "writing"
        assert saved["correction/retained-entry-owner.json"]["checks"]["map_qualification"] == "failed"
        raise ReachedAuthoring

    def persist(_run, _owner, **_kwargs):
        assert "editorial/zone-valley/guide-selection.json" in saved

    monkeypatch.setattr("pipeline.research.guide_corrections.run_entry_correction", reject)
    monkeypatch.setattr("pipeline.research.guide_corrections.selection_phase", reject)
    monkeypatch.setattr("pipeline.research.guide_corrections._authored_return", authored)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", persist)
    with pytest.raises(ReachedAuthoring):
        _execute_child(run, f.loaded, f.request, admission, accepted_checkpoint=checkpoint)
