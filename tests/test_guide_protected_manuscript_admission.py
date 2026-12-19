"""Ordinary admission distinguishes protected old prose from current entry work.

Existing factories provide real authoring/owner/checkpoint seals and originals.
Only the separately tested spending-policy requalification is isolated.
"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import reauthorize
from test_guide_decision_context import context_fixture
from test_guide_entry_checkpoint import fixture as checkpoint_fixture
from test_guide_protected_authoring import authored_parent

from pipeline.research.guide_correction_contracts import (
    GuideCorrectionInputRole,
    GuideCorrectionRecordBinding,
    validate_correction_request,
)
from pipeline.research.guide_correction_cycle import (
    AuthorizedContinuationAuthorityV3,
    QualifiedAuthorizedContinuation,
    qualify_accepted_entry_checkpoint,
)
from pipeline.research.guide_decision_context import build_decision_context
from pipeline.research.guide_owner_inputs import _verified_owner_inputs, protected_authoring_inputs
from pipeline.research.runtime import canonical_bytes, digest


def admission_fixture(tmp_path, correction, monkeypatch, *, disconnected=False):
    _, request, snapshot, roots = context_fixture(tmp_path / "context", correction)
    old = authored_parent(tmp_path / "old-manuscript", monkeypatch)
    protected, owner = protected_authoring_inputs(old.loaded, owner=old.owner, phases=old.phases)
    protected.validate(library=old.loaded.library)
    provenance = owner.provenance.model_copy(update={"selection": None, "selection_proposal": None,
        "immutable_inputs": [] if disconnected else owner.provenance.immutable_inputs})
    current_owner = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=owner.library,
        records=owner.source_records, by_owner=owner.by_owner, provenance=provenance, artifact_roots=owner.artifact_roots)
    current = checkpoint_fixture(tmp_path / "current-entry", correction, supplied_owner=current_owner, depiction="standing")
    checkpoint = qualify_accepted_entry_checkpoint(current.loaded)
    checkpoint.validate()
    roots = {**roots, **owner.artifact_roots, **checkpoint.artifact_roots}
    absent = {"page", "selection", "selection_proposal", "author_draft", "prepared_draft", "review"}
    plans = {row.role: row for row in old.loaded.artifact_roles if row.role in {"plan_proposal", "prepared_plan"}}
    roles = tuple(GuideCorrectionInputRole(role=row.role, absence="not_yet_created") if row.role in absent
        else plans[row.role] if row.role in plans
        else GuideCorrectionInputRole(role="entries", artifacts=(checkpoint.selection_predecessor_bindings["entries"],))
        if row.role == "entries" else row for row in request.inputs)
    decision = build_decision_context(SimpleNamespace(entries=current_owner.entries, selection_proposal=None,
        artifact_roles=roles, page_id=current_owner.basis.metadata.id, depiction_key="standing",
        parent_manifest=checkpoint.parent_manifest, source_bindings=checkpoint.source_bindings), "entries").context
    raw_key = current_owner.basis.metadata.id, "retained_author_payload"
    raw_hash = digest(protected.raw_draft.model_dump(mode="json"))
    request = request.model_copy(update={"parent_run_id": current.loaded.parent_run_id,
        "parent_manifest": checkpoint.parent_manifest, "correction_root_run_id": current.loaded.parent_run_id,
        "root_manifest": checkpoint.parent_manifest, "page_id": raw_key[0], "depiction_key": "standing",
        "parent_page_sha256": protected.prepared_draft.page_sha256, "inputs": roles,
        "sources": checkpoint.source_bindings, "decision_context": decision,
        "question_revisions": {q.key: q.question_sha256 for q in decision.owner_question_versions},
        "preserved_records": (*request.preserved_records, GuideCorrectionRecordBinding(target_key=raw_key[0],
            field_name=raw_key[1], canonical_sha256=raw_hash))})
    request = reauthorize(request, roots, adjudication=request.adjudication.model_copy(update={
        "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256, "page_id": request.page_id,
        "page_sha256": request.parent_page_sha256, "source_bindings_sha256": digest(request.sources.model_dump(mode="json"))}))
    snapshot = replace(snapshot, parent_run_id=request.parent_run_id, parent_manifest=request.parent_manifest,
        correction_root_run_id=request.correction_root_run_id, root_manifest=request.root_manifest,
        page_id=request.page_id, depiction_key=request.depiction_key, page_sha256=request.parent_page_sha256,
        inputs=roles, sources=request.sources, decision_context=decision, question_revisions=request.question_revisions,
        record_hashes={**snapshot.record_hashes, raw_key: raw_hash},
        required_preserved_records=snapshot.required_preserved_records | {raw_key})
    binding = request.parent_manifest.model_dump(mode="json")
    authority = AuthorizedContinuationAuthorityV3.model_validate_json(canonical_bytes({
        **{key: binding for key in ("policy", "authorization", "review", "original_claim", "original_request",
            "predecessor_claim", "predecessor_request", "terminal_manifest", "terminal_runtime", "terminal_report",
            "terminal_successor", "owner_input_bundle", "accepted_entry_checkpoint", "handoff_authorization")},
        "predecessor": "original", "native_artifacts": [binding], "source_artifacts": [binding],
        "accounting_sha256": digest("unit accounting"), "new_request_sha256": digest(request.model_dump(mode="json")),
        "max_calls": 1, "max_tokens": 100, "duration_seconds": 500, "prior_continuation_claims": [],
        "prior_history_sha256": digest([]), "max_attempts": 16}))
    token = QualifiedAuthorizedContinuation(authority, roots, {}, checkpoint)

    def bound(current_snapshot, qualified, **_kwargs):
        # Isolate spending authentication only. The actual domain/checkpoint
        # seals and the ordinary admission checks below still run.
        if qualified.work_checkpoint is not None:
            qualified.work_checkpoint.validate()
        return current_snapshot

    monkeypatch.setattr("pipeline.research.guide_correction_cycle.bind_authorized_continuation_snapshot", bound)
    return request, snapshot, roots, token, protected


def test_ordinary_admission_retains_old_manuscript_without_accepting_current_authoring(tmp_path, correction, monkeypatch):
    request, snapshot, roots, token, protected = admission_fixture(tmp_path, correction, monkeypatch)
    admitted = validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000,
        authorized_continuation=token, protected_authoring=protected)
    assert admitted.request_sha256 == digest(request.model_dump(mode="json"))
    assert token.work_checkpoint.owner_inputs.selection is None and protected.selection is not None
    assert request.parent_page_sha256 == protected.prepared_draft.page_sha256
    assert all(row.absence == "not_yet_created" for row in request.inputs
        if row.role in {"page", "selection", "selection_proposal", "author_draft", "prepared_draft", "review"})
    assert not admitted.canonical_output_path.exists()
    assert {"source_review", "distinct_view_reader_reviews", "map_qualification"} <= set(request.required_checks)


@pytest.mark.parametrize("fault", ["no_cap", "declaration", "seal", "page", "request_raw", "snapshot_raw",
    "disconnected", "wrong_absence", "missing_plan", "no_authority", "no_checkpoint"])
def test_protected_old_lineage_requires_the_exact_capability_and_current_binding(tmp_path, correction, monkeypatch, fault):
    request, snapshot, roots, token, protected = admission_fixture(tmp_path, correction, monkeypatch,
        disconnected=fault == "disconnected")
    if fault == "no_cap":
        protected = None
    elif fault == "declaration":
        protected = protected.recipe
    elif fault == "seal":
        protected = replace(protected, _capability=object())
    elif fault == "page":
        request = request.model_copy(update={"parent_page_sha256": digest("another protected page")})
        snapshot = replace(snapshot, page_sha256=request.parent_page_sha256)
    elif fault == "request_raw":
        request = request.model_copy(update={"preserved_records": tuple(row.model_copy(update={
            "canonical_sha256": digest("another raw manuscript")}) if row.field_name == "retained_author_payload"
            else row for row in request.preserved_records)})
    elif fault == "snapshot_raw":
        snapshot = replace(snapshot, record_hashes={**snapshot.record_hashes,
            (request.page_id, "retained_author_payload"): digest("another raw manuscript")})
    elif fault in {"wrong_absence", "missing_plan"}:
        name = "page" if fault == "wrong_absence" else "prepared_plan"
        roles = tuple(GuideCorrectionInputRole(role=name, absence="not_applicable") if row.role == name else row
            for row in request.inputs)
        request, snapshot = request.model_copy(update={"inputs": roles}), replace(snapshot, inputs=roles)
    elif fault == "no_authority":
        token = None
    elif fault == "no_checkpoint":
        token = replace(token, work_checkpoint=None)
    with pytest.raises(ValueError, match="retained_manuscript_lineage_missing|Protected authoring changed"):
        validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000,
            authorized_continuation=token, protected_authoring=protected)
