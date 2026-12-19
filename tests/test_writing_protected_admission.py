"""The sealed writing checkpoint keeps current plans and old prose separate."""
from types import SimpleNamespace

import pytest
import test_guide_writing_checkpoint as writing
from test_guide_authorized_continuation import fixture as authority_fixture
from test_guide_correction_contracts import correction as correction
from test_guide_protected_authoring import authored_parent

from pipeline.research.guide_correction_contracts import (
    GuideCorrectionInputRole,
    GuideCorrectionRecordBinding,
    _protected_manuscript_at_qualified_checkpoint,
)
from pipeline.research.guide_correction_cycle import (
    AuthorizedContinuationAuthorityV3,
    QualifiedAuthorizedContinuation,
    qualify_accepted_entry_checkpoint,
)
from pipeline.research.guide_owner_inputs import protected_authoring_inputs
from pipeline.research.runtime import canonical_bytes, digest


@pytest.mark.parametrize("fault", [None, "missing_selection", "foreign_plan", "raw_protection", "review_absence", "plan_bytes"])
def test_sealed_writing_checkpoint_can_retain_its_original_manuscript(tmp_path, correction, monkeypatch, fault):
    parent = authored_parent(tmp_path / "authored", monkeypatch)
    protected, owner = protected_authoring_inputs(parent.loaded, owner=parent.owner, phases=parent.phases)
    parent.f.owner = owner
    monkeypatch.setattr(writing, "planning_fixture", lambda *_args: parent.f)
    f = writing.fixture(tmp_path / "checkpoint", correction, monkeypatch)
    checkpoint = qualify_accepted_entry_checkpoint(f.loaded)
    checkpoint.validate()
    roles = {row.role: row for row in parent.loaded.artifact_roles}
    for name in ("selection", "selection_proposal"):
        roles[name] = GuideCorrectionInputRole(role=name, artifacts=(getattr(owner.provenance.producers, name),))
    for name in ("page", "author_draft", "prepared_draft", "review"):
        roles[name] = GuideCorrectionInputRole(role=name, absence="not_yet_created")
    request = checkpoint.parent_request.model_copy(update={"parent_manifest": checkpoint.parent_manifest,
        "parent_run_id": checkpoint.parent_request.execution.child_run_id,
        "parent_page_sha256": protected.prepared_draft.page_sha256,
        "inputs": tuple(roles.values()), "sources": checkpoint.source_bindings})
    raw_hash = digest(protected.raw_draft.model_dump(mode="json"))
    preserved = GuideCorrectionRecordBinding(target_key=request.page_id, field_name="retained_author_payload", canonical_sha256=raw_hash)
    request = request.model_copy(update={"preserved_records": (preserved,)})
    snapshot = SimpleNamespace(record_hashes={(request.page_id, "retained_author_payload"): raw_hash})
    # Spending authority has a separate native/accounting fixture. Its type is
    # reused here; checkpoint/planning/protected seals and artifact checks stay real.
    policy = authority_fixture(tmp_path / "policy", correction)
    authority = AuthorizedContinuationAuthorityV3.model_validate_json(canonical_bytes({
        **policy.authority.model_dump(mode="json"), "schema_version": "authorized_continuation_authority.v3",
        "prior_continuation_claims": [], "prior_history_sha256": digest([]), "max_attempts": 16,
        "accepted_entry_checkpoint": checkpoint.state.model_dump(mode="json"),
        "handoff_authorization": checkpoint.state.model_dump(mode="json")}))
    qualified = QualifiedAuthorizedContinuation(authority, {}, {}, checkpoint)
    if fault == "missing_selection":
        roles["selection"] = GuideCorrectionInputRole(role="selection", absence="not_yet_created")
    elif fault == "foreign_plan":
        reference = roles["prepared_plan"].artifacts[0]
        source = owner.artifact_roots[reference.root_id] / reference.path
        other = source.with_name("same-plan-different-producer.json")
        other.write_bytes(source.read_bytes())
        changed = reference.model_copy(update={"path": other.relative_to(owner.artifact_roots[reference.root_id]).as_posix()})
        roles["prepared_plan"] = GuideCorrectionInputRole(role="prepared_plan", artifacts=(changed,))
    elif fault == "raw_protection":
        request = request.model_copy(update={"preserved_records": (preserved.model_copy(update={"canonical_sha256": "a" * 64}),)})
    elif fault == "review_absence":
        roles["review"] = GuideCorrectionInputRole(role="review", absence="not_applicable")
    elif fault == "plan_bytes":
        reference = roles["prepared_plan"].artifacts[0]
        (owner.artifact_roots[reference.root_id] / reference.path).write_bytes(b"changed bound plan")
    if fault == "plan_bytes":
        with pytest.raises(ValueError):
            _protected_manuscript_at_qualified_checkpoint(request, roles, snapshot, qualified, protected)
    else:
        assert _protected_manuscript_at_qualified_checkpoint(request, roles, snapshot, qualified, protected) is (fault is None)
