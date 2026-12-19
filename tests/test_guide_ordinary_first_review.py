"""A genuine ordinary linked page may have no completed first review yet.

Uses the existing explicit preauthenticated-native fixture seam; actual source,
plan/prose/link finalizers and capability seals remain real. Not a cold run.
"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_review_checkpoint import linked_parent, review_for

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideCorrectionInputRole,
    GuideCorrectionRecordBinding,
    _first_review_of_ordinary_parent,
    validate_correction_request,
)
from pipeline.research.guide_owner_inputs import _current_root, _verified_owner_inputs
from pipeline.research.runtime import canonical_bytes, digest


def ordinary_case(tmp_path, correction, monkeypatch):
    request, snapshot, roots = correction
    f = linked_parent(tmp_path / "native", monkeypatch)
    run = f.parent.f.run
    run.manifest["frozen"]["campaign_id"] = "shared"
    run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
    (run.directory / "run-manifest.json").write_bytes(canonical_bytes(run.manifest))
    root = _current_root(run)
    parent_ref = root.read("run-manifest.json")[1]
    old = f.owner
    f.owner = _verified_owner_inputs(basis=old.basis, entries=old.entries, library=old.library,
        records=old.source_records, by_owner=old.by_owner, selection=old.selection,
        selection_proposal=old.selection_proposal,
        provenance=old.provenance.model_copy(update={"parent_manifest": parent_ref}),
        artifact_roots={root.root_id: root.path})
    f.loaded = replace(f.loaded, owner_inputs=f.owner, parent_root=root.path,
        parent_manifest=parent_ref, parent_run_id=run.run_id)
    review, loaded, _ = review_for(f)
    owner, page = review.owner_inputs, review.prepared_draft
    actual = {role.role: role for role in loaded.artifact_roles}
    actual["selection"] = GuideCorrectionInputRole(role="selection",
        artifacts=(owner.provenance.producers.selection,))
    actual["selection_proposal"] = GuideCorrectionInputRole(role="selection_proposal",
        artifacts=(owner.provenance.producers.selection_proposal,))
    actual["review"] = GuideCorrectionInputRole(role="review", absence="not_yet_created")
    roles = tuple(actual.get(role.role, role) for role in request.inputs)
    sources = request.sources.model_copy(update={"reader_view_sha256": owner.library.view_digest,
        "capture_view_sha256": owner.library.source_view_ref})
    records = {**snapshot.record_hashes,
        (owner.basis.metadata.id, "retained_author_payload"): digest(review.raw_author_payload.model_dump(mode="json")),
        (owner.basis.metadata.id, "basis_semantics"): digest({"research": owner.basis.research.model_dump(mode="json"),
            "boundary": owner.basis.boundary.model_dump(mode="json")})}
    preserved = tuple(GuideCorrectionRecordBinding(target_key=key[0], field_name=key[1], canonical_sha256=value)
        for key, value in sorted(records.items()) if key != ("story-1", "entries"))
    evidence = tuple(owner.source_records)[:1]
    justification = request.justification.model_copy(update={"original_evidence_ids": evidence})
    adjudication = request.adjudication.model_copy(update={
        "justification_sha256": digest(justification.model_dump(mode="json")),
        "parent_manifest_raw_sha256": parent_ref.raw_sha256, "page_id": owner.basis.metadata.id,
        "page_sha256": page.page_sha256, "source_bindings_sha256": digest(sources.model_dump(mode="json")),
        "original_evidence_ids": evidence})
    auth = tmp_path / "authorization"
    roots = {**roots, **owner.artifact_roots, "authorization": auth}
    auth.mkdir()
    def authorize(name, value):
        return save_binding(auth, name, value.model_dump(mode="json")).model_copy(update={"root_id": "authorization"})
    request = request.model_copy(update={"parent_run_id": run.run_id, "correction_root_run_id": run.run_id,
        "parent_manifest": parent_ref, "root_manifest": parent_ref, "page_id": owner.basis.metadata.id,
        "depiction_key": owner.provenance.depiction_key, "parent_page_sha256": page.page_sha256,
        "inputs": roles, "sources": sources, "preserved_records": preserved,
        "justification": justification, "adjudication": adjudication,
        "justification_artifact": authorize("justification.json", justification),
        "adjudication_artifact": authorize("adjudication.json", adjudication)})
    snapshot = replace(snapshot, parent_run_id=run.run_id, correction_root_run_id=run.run_id,
        parent_manifest=parent_ref, root_manifest=parent_ref, page_id=request.page_id,
        depiction_key=request.depiction_key, page_sha256=page.page_sha256,
        inputs=roles, sources=sources, record_hashes=records,
        qualified_evidence_ids=frozenset(owner.source_records))
    return request, snapshot, roots, review, run.manifest


def test_first_ordinary_linked_page_admits_only_with_real_review_seal(tmp_path, correction, monkeypatch):
    request, snapshot, roots, review, _ = ordinary_case(tmp_path, correction, monkeypatch)
    with pytest.raises(CorrectionContractProblem, match="retained_manuscript_lineage_missing"):
        validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000)
    admission = validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000,
        ordinary_review_inputs=review)
    assert admission.request_sha256 == digest(request.model_dump(mode="json"))
    assert set(request.required_checks) >= {"source_review", "distinct_view_reader_reviews", "map_qualification"}
    assert review.prepared_draft.page_sha256 == request.parent_page_sha256
    assert not any(role.artifacts for role in request.inputs if role.role == "review")


@pytest.mark.parametrize("fault", ["declaration", "forged-seal", "wrong-page", "wrong-depiction",
    "wrong-parent", "wrong-source", "wrong-author", "wrong-basis", "wrong-role-producer",
    "unavailable-review", "already-reviewed", "correction-parent", "rank-owner", "missing-other-role"])
def test_ordinary_first_review_exception_rejects_unrelated_or_unproved_states(tmp_path, correction, monkeypatch, fault):
    request, snapshot, roots, review, parent = ordinary_case(tmp_path, correction, monkeypatch)
    roles = {role.role: role for role in request.inputs}
    if fault == "declaration":
        review = SimpleNamespace(owner_inputs=review.owner_inputs)
    elif fault == "forged-seal":
        review = replace(review, _capability=object())
    elif fault == "wrong-page":
        request = request.model_copy(update={"page_id": "zone-other"})
    elif fault == "wrong-depiction":
        request = request.model_copy(update={"depiction_key": "later"})
    elif fault == "wrong-parent":
        request = request.model_copy(update={"parent_manifest": request.parent_manifest.model_copy(
            update={"raw_sha256": digest("other-parent")}), "root_manifest": request.root_manifest.model_copy(
            update={"raw_sha256": digest("other-parent")})})
    elif fault == "wrong-source":
        snapshot = replace(snapshot, sources=snapshot.sources.model_copy(update={"reader_view_sha256": digest("other-source")}))
    elif fault in {"wrong-author", "wrong-basis"}:
        key = (request.page_id, "retained_author_payload" if fault == "wrong-author" else "basis_semantics")
        snapshot = replace(snapshot, record_hashes={**snapshot.record_hashes, key: digest("other-content")})
    elif fault == "wrong-role-producer":
        roles["page"] = roles["page"].model_copy(update={"artifacts": roles["plan_proposal"].artifacts})
    elif fault == "unavailable-review":
        roles["review"] = GuideCorrectionInputRole(role="review", absence="not_applicable")
    elif fault == "already-reviewed":
        roles["review"] = GuideCorrectionInputRole(role="review", artifacts=roles["page"].artifacts)
    elif fault == "correction-parent":
        parent = {**parent, "frozen": {**parent["frozen"], "guide_correction_lineage": {}}}
    elif fault == "rank-owner":
        request = request.model_copy(update={"owner": "selection", "kind": "rank_coverage_reconciliation"})
    else:
        roles["author_draft"] = GuideCorrectionInputRole(role="author_draft", absence="not_yet_created")
    try:
        accepted = _first_review_of_ordinary_parent(request, roles, snapshot, parent, review)
    except ValueError:
        accepted = False
    assert not accepted


@pytest.mark.parametrize("missing_check", ["source_review", "distinct_view_reader_reviews"])
def test_first_ordinary_review_admission_does_not_waive_any_independent_review(tmp_path, correction, monkeypatch, missing_check):
    request, snapshot, roots, review, _ = ordinary_case(tmp_path, correction, monkeypatch)
    request = request.model_copy(update={"required_checks": tuple(
        check for check in request.required_checks if check != missing_check)})
    with pytest.raises(CorrectionContractProblem, match="correction_downstream_check_missing"):
        validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000,
            ordinary_review_inputs=review)
