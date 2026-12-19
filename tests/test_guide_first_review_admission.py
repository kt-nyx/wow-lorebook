"""Ordinary admission may resume a checked manuscript before its first review.

The real checkpoint/linked manuscript fixture supplies issued domain seals.
Only independent spending-authority requalification is isolated here; its real
policy/accounting tests remain separate. All ordinary request guards run.
"""
from dataclasses import replace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import reauthorize
from test_guide_decision_context import context_fixture
from test_guide_review_checkpoint import review_checkpoint

from pipeline.research.guide_correction_contracts import (
    GuideCorrectionInputRole,
    validate_correction_request,
)
from pipeline.research.guide_correction_cycle import (
    AuthorizedContinuationAuthorityV3,
    QualifiedAuthorizedContinuation,
    qualify_accepted_entry_checkpoint,
)
from pipeline.research.runtime import canonical_bytes, digest


def admission_fixture(tmp_path, correction, monkeypatch):
    _, request, snapshot, roots = context_fixture(tmp_path / "context", correction)
    f, review, _ = review_checkpoint(tmp_path / "checked", correction, monkeypatch)
    checkpoint = qualify_accepted_entry_checkpoint(f.loaded)
    checkpoint.validate()
    roots = {**roots, **checkpoint.artifact_roots}
    page_hash = review.prepared_draft.page_sha256
    roles = tuple(GuideCorrectionInputRole(role="review", absence="not_yet_created")
        if role.role == "review" else role for role in request.inputs)
    context = request.decision_context.model_copy(update={"page_id": checkpoint.parent_request.page_id,
        "depiction_key": checkpoint.parent_request.depiction_key, "parent_manifest": checkpoint.parent_manifest,
        "sources": checkpoint.source_bindings})
    request = request.model_copy(update={"parent_run_id": f.root.name, "parent_manifest": checkpoint.parent_manifest,
        "correction_root_run_id": f.root.name, "root_manifest": checkpoint.parent_manifest,
        "page_id": checkpoint.parent_request.page_id, "depiction_key": checkpoint.parent_request.depiction_key,
        "parent_page_sha256": page_hash, "inputs": roles, "sources": checkpoint.source_bindings,
        "decision_context": context})
    request = reauthorize(request, roots, adjudication=request.adjudication.model_copy(update={
        "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256,
        "page_id": request.page_id, "page_sha256": page_hash,
        "source_bindings_sha256": digest(request.sources.model_dump(mode="json"))}))
    snapshot = replace(snapshot, parent_run_id=request.parent_run_id, parent_manifest=request.parent_manifest,
        correction_root_run_id=request.correction_root_run_id, root_manifest=request.root_manifest,
        page_id=request.page_id, depiction_key=request.depiction_key, page_sha256=page_hash,
        inputs=roles, sources=request.sources, decision_context=context)
    binding = request.parent_manifest.model_dump(mode="json")
    authority = AuthorizedContinuationAuthorityV3.model_validate_json(canonical_bytes({
        **{key: binding for key in ("policy", "authorization", "review", "original_claim", "original_request",
            "predecessor_claim", "predecessor_request", "terminal_manifest", "terminal_runtime", "terminal_report",
            "terminal_successor", "owner_input_bundle", "accepted_entry_checkpoint", "handoff_authorization")},
        "predecessor": "original", "native_artifacts": [binding], "source_artifacts": [binding],
        "accounting_sha256": digest("unit accounting"), "new_request_sha256": digest(request.model_dump(mode="json")),
        "max_calls": 1, "max_tokens": 100, "duration_seconds": 500, "prior_continuation_claims": [],
        "prior_history_sha256": digest([]), "max_attempts": 16}))
    qualified = QualifiedAuthorizedContinuation(authority, roots, {}, checkpoint)

    def bound(current_snapshot, token, **_kwargs):
        # The genuine domain capability is not manufactured or bypassed. Only
        # spending-policy authentication, independently covered elsewhere, is
        # treated as already done before exercising ordinary contract admission.
        assert isinstance(token, QualifiedAuthorizedContinuation)
        if token.work_checkpoint is not None:
            token.work_checkpoint.validate()
        return current_snapshot

    monkeypatch.setattr("pipeline.research.guide_correction_cycle.bind_authorized_continuation_snapshot", bound)
    return request, snapshot, roots, qualified


def test_ordinary_admission_accepts_genuine_first_review_checkpoint(tmp_path, correction, monkeypatch):
    request, snapshot, roots, token = admission_fixture(tmp_path, correction, monkeypatch)
    admitted = validate_correction_request(request, snapshot=snapshot, roots=roots,
        now_unix=1000, authorized_continuation=token)
    assert admitted.request_sha256 == digest(request.model_dump(mode="json"))
    assert not admitted.canonical_output_path.exists()
    assert "source_review" in request.required_checks and "distinct_view_reader_reviews" in request.required_checks


@pytest.mark.parametrize("fault", ["no_authority", "no_checkpoint", "wrong_absence", "missing_plan", "other_page"])
def test_first_review_exception_does_not_waive_other_lineage(tmp_path, correction, monkeypatch, fault):
    request, snapshot, roots, token = admission_fixture(tmp_path, correction, monkeypatch)
    if fault == "no_authority":
        token = None
    elif fault == "no_checkpoint":
        token = replace(token, work_checkpoint=None)
    elif fault == "other_page":
        request = request.model_copy(update={"parent_page_sha256": digest("another linked page")})
        snapshot = replace(snapshot, page_sha256=request.parent_page_sha256)
    else:
        missing = "review" if fault == "wrong_absence" else "prepared_plan"
        roles = tuple(GuideCorrectionInputRole(role=missing, absence="not_applicable")
            if role.role == missing else role for role in request.inputs)
        request, snapshot = request.model_copy(update={"inputs": roles}), replace(snapshot, inputs=roles)
    with pytest.raises(ValueError, match="correction_retained_manuscript_lineage_missing"):
        validate_correction_request(request, snapshot=snapshot, roots=roots, now_unix=1000, authorized_continuation=token)
