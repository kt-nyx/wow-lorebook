"""Phase ownership, immutable identity, and actual-delivery regressions."""
from __future__ import annotations

from copy import deepcopy

import pytest
from test_evaluation_importers import _edit, _load, _write
from test_evaluation_importers import archive as archive
from test_research_captures import capture, pointer

from pipeline.evaluation.evidence import verify_original_records
from pipeline.evaluation.importers import _Archive, _hydrate
from pipeline.evaluation.models import ArchiveRoot
from pipeline.evaluation.source_headers import (
    SourceHeaderProblem,
    admit_originals,
    resolve_phase_documents,
)
from pipeline.evaluation.store import CaseStore
from pipeline.research.capture_library import CaptureBinding, reader_view_digest
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.runtime import digest


def adapter(root, output):
    owner = ArchiveRoot(root_id="archive-test", path=str(root))
    archive = _Archive(CaseStore(output, archives=(owner,)), owner)
    archive.manifest, _ = archive.read("run-manifest.json")
    path = next(path for path in archive.manifest["artifacts"] if path.endswith("-source.json"))
    phase, _ = archive.read(path, manifested=True)
    return archive, phase, path


def acquisition(root, archive, phase, *, add_phase=True):
    store = CaptureStore(root / "sources/objects")
    base, _ = archive.read("source-view.json", manifested=True)
    before = SourceView.model_validate_json((root / f"sources/objects/views/{base['source_view_ref'][:2]}/{base['source_view_ref']}.json").read_bytes())
    cap = capture(store, parser_version="post-seed.v1")
    store.put_capture(cap)
    after = SourceView(capture_digests=(*before.capture_digests, cap.digest))
    store.put_view(after)
    request = dict(name="capture_wiki_page", arguments={"candidate_id": "observed-handle"},
                   role="guide-research", permission_error=None)
    action = dict(name=request["name"], arguments=request["arguments"], operation_id="post-seed", offered=False)
    receipt = dict(schema_version="source_tool_result.v1", status="completed", request=request,
        fingerprint=digest(request), before_view=before.digest, after_view=after.digest,
        result={"unread": True}, result_hash=digest({"unread": True}), issued_records={}, candidates={}, registry_state={})
    receipt["effects_hash"] = digest({key: receipt[key] for key in ("after_view", "issued_records", "candidates", "registry_state")})
    _write(root, "sources/results/post-seed.json", receipt)
    bindings = {**base["bindings"], cap.digest: CaptureBinding().model_dump(mode="json")}
    phase["header"]["input_hashes"]["source_view"] = reader_view_digest(after.digest, bindings)
    if add_phase:
        retained = deepcopy(phase)
        retained["source_reads"] = [action]
        path = "editorial/prior-acquisition.json"
        hashed = _write(root, path, retained)
        archive.manifest["artifacts"][path] = hashed
    return cap, after, action, receipt


def test_post_seed_chain_recovers_headers_without_importing_unread_text(archive, tmp_path):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    cap, after, _, _ = acquisition(archive, source, phase)
    resolved = resolve_phase_documents(source, phase)
    assert resolved.source_view == after
    assert resolved.reader_view_digest == phase["header"]["input_hashes"]["source_view"]
    assert resolved.reader_view_digest != after.digest
    assert resolved.documents["doc-" + cap.digest[:12]]["revision_id"] == cap.identity.revision_key
    assert not resolved.delivered_result_digests  # Unread acquisition is metadata only.


def test_unreferenced_future_receipt_is_not_admitted(archive, tmp_path):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    acquisition(archive, source, phase, add_phase=False)
    with pytest.raises(SourceHeaderProblem, match="source_phase_view_chain_incomplete"):
        resolve_phase_documents(source, phase)


@pytest.mark.parametrize("supplied", [False, True])
def test_future_original_does_not_pass_phase_membership(archive, tmp_path, supplied):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    resolved = resolve_phase_documents(source, phase)
    objects = CaptureStore(archive / "sources/objects")
    cap = capture(objects, parser_version="future.v1")
    objects.put_capture(cap)
    row = dict(evidence_id="future", document_id="doc-" + cap.digest[:12], text=cap.blocks[0].text,
               pointer_status="resolved", block_index=0, start=0, end=len(cap.blocks[0].text))
    if supplied:
        row["pointer"] = pointer(cap, 0, len(cap.blocks[0].text)).model_dump(mode="json")
    rows = _hydrate([row], resolved.documents)
    verified = verify_original_records(rows, capture_store=objects, source_view=resolved.source_view,
                                       delivery_status="starting_packet_verified")
    admitted = admit_originals(verified, resolved.source_view)
    assert not admitted[0].eligible_for_factual_pass
    if supplied:
        assert verified[0].eligible_for_factual_pass  # Lower-level standalone resolver remains compatible.
        assert admitted[0].qualifiers["verification_error_code"] == "capture_outside_phase_view"
    else:
        assert admitted[0].qualifiers["header_resolution_error_code"] == "phase_document_header_unavailable"


def test_admitted_supplied_pointer_and_explicit_exclusions(archive, tmp_path):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    resolved = resolve_phase_documents(source, phase)
    objects = CaptureStore(archive / "sources/objects")
    cap = objects.get_capture(resolved.source_view.capture_digests[0])
    rows = [dict(evidence_id="original", text=cap.blocks[0].text,
                 pointer=pointer(cap, 0, len(cap.blocks[0].text)).model_dump(mode="json"))]
    for index, exclusion in enumerate([{"kind": "context"}, {"pointer_status": "unresolved"},
        {"source_provenance": "legacy_derived_parser_observation"}, {"kind": "unavailable"}]):
        rows.append({**rows[0], "evidence_id": f"excluded-{index}", **exclusion})
    result = admit_originals(verify_original_records(rows, capture_store=objects,
        source_view=resolved.source_view, delivery_status="starting_packet_verified"), resolved.source_view)
    assert result[0].eligible_for_factual_pass
    assert all(not row.eligible_for_factual_pass for row in result[1:])


def test_conflicting_snapshot_owner_is_an_error(archive, tmp_path):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    _edit(archive, "source-view.json", lambda value: value["documents"]["saved-doc"].update(revision_id="mw:999"), rehash=True)
    source.manifest, _ = source.read("run-manifest.json")
    with pytest.raises(SourceHeaderProblem, match="source_document_owner_conflict"):
        resolve_phase_documents(source, phase)


def test_saved_matching_checkpoint_wins_over_seed(archive, tmp_path):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    cap, view, _, _ = acquisition(archive, source, phase, add_phase=False)
    base, _ = source.read("source-view.json")
    documents = {**base["documents"], "doc-" + cap.digest[:12]: {
        "capture_digest": cap.digest, "source_id": cap.identity.source_id, "revision_id": cap.identity.revision_key}}
    checkpoint = dict(source_view_ref=view.digest, documents=documents,
        bindings={**base["bindings"], cap.digest: CaptureBinding().model_dump(mode="json")},
        view_digest=phase["header"]["input_hashes"]["source_view"])
    source.manifest["artifacts"]["checkpoint-source-view.json"] = _write(archive, "checkpoint-source-view.json", checkpoint)
    result = resolve_phase_documents(source, phase)
    assert len(result.documents) == 2
    assert all(row["artifact_ref"]["path"] == "checkpoint-source-view.json" for row in result.header_origins.values())


def test_matching_snapshot_rejects_selected_action_outside_final_phase_view(archive, tmp_path):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    final_reader_digest = phase["header"]["input_hashes"]["source_view"]
    _, _, action, _ = acquisition(archive, source, phase, add_phase=False)
    # A matching snapshot cannot excuse an action that claims a future capture
    # outside that snapshot's final phase membership.
    phase["header"]["input_hashes"]["source_view"] = final_reader_digest
    phase["source_reads"] = [action]
    with pytest.raises(SourceHeaderProblem, match="source_action_outside_phase_view"):
        resolve_phase_documents(source, phase)


@pytest.mark.parametrize("fault", ["fingerprint", "result_hash", "effects_hash", "before_view"])
def test_corrupt_replay_receipt_fails(archive, tmp_path, fault):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    _, _, _, receipt = acquisition(archive, source, phase)
    receipt[fault] = "0" * 64
    _write(archive, "sources/results/post-seed.json", receipt)
    with pytest.raises(SourceHeaderProblem, match="source_action_binding_mismatch|source_phase_view_chain_incomplete"):
        resolve_phase_documents(source, phase)


def test_wrong_reader_hash_domain_fails(archive, tmp_path):
    source, phase, _ = adapter(archive, tmp_path / "adapter")
    value, _ = source.read("source-view.json")
    phase["header"]["input_hashes"]["source_view"] = value["source_view_ref"]
    with pytest.raises(SourceHeaderProblem, match="source_phase_view_chain_incomplete"):
        resolve_phase_documents(source, phase)


def test_successor_predecessor_binding_is_immutable_and_repeatable(archive, tmp_path):
    from pipeline.evaluation.importers import _case_id
    # Build a historical store from a completed synthetic import; the prior
    # identity shape is the old archive/page identity, without successor suffix.
    collection, _, cases = _load(archive, tmp_path / "first")
    prior = CaseStore(tmp_path / "prior", archives=collection.archives)
    for case in cases:
        prior.put_case(case.model_copy(update={"case_id": _case_id(case.archive_id, case.page_id)}))
    prior.put_collection(collection.model_copy(update={
        "case_ids": tuple(_case_id(case.archive_id, case.page_id) for case in cases)}))
    before = {path: path.read_bytes() for path in prior.root.rglob("*.json")}
    imported, _, successors = _load(archive, tmp_path / "successor", predecessor_root=prior.root)
    assert _load(archive, tmp_path / "successor", predecessor_root=prior.root)[0] == imported
    assert all(case.provenance["predecessor_case"]["binding_status"] == "verified" for case in successors)
    assert all(case.provenance["predecessor_case"]["case_sha256"] != case.digest for case in successors)
    assert all(path.read_bytes() == data for path, data in before.items())


@pytest.mark.parametrize("packed", [False, True])
def test_same_phase_acquisition_uses_final_view_and_actual_delivery(archive, tmp_path, packed):
    import base64
    import json
    from hashlib import sha256

    from pipeline.research.runtime import canonical_bytes
    from pipeline.research.stage import _source_result

    source, phase, phase_path = adapter(archive, tmp_path / "adapter")
    cap, final_view, action, receipt = acquisition(archive, source, phase, add_phase=False)
    row = dict(evidence_id="same-phase-original", text=cap.blocks[0].text,
        document_id="doc-" + cap.digest[:12], pointer_status="resolved", block_index=0,
        start=0, end=len(cap.blocks[0].text))
    raw = {"units": [row], "document_id": row["document_id"]}
    receipt.update(result=raw, result_hash=digest(raw))
    _write(archive, "sources/results/post-seed.json", receipt)
    output = _source_result(raw) if packed else raw
    action["delivery_path"] = "source-deliveries/post-seed.json"
    delivery = dict(schema_version="source_delivery.v1", helper_result_digest=digest(output),
        delivered_result=output, delivered_result_digest=digest(output), original_evidence_offered=True)
    delivery_hash = _write(archive, action["delivery_path"], delivery)
    phase["source_reads"] = [action]
    phase["history"].extend([
        {"type": "function_call", "call_id": "same-phase-call", "name": action["name"],
         "arguments": json.dumps(action["arguments"])},
        {"type": "function_call_output", "call_id": "same-phase-call", "output": canonical_bytes(output).decode()}])
    phase_hash = _write(archive, phase_path, phase)
    _edit(archive, "run-manifest.json", lambda value: value["artifacts"].update({
        phase_path: phase_hash, action["delivery_path"]: delivery_hash}))
    request = {"operation_id": "saved-source-1", "host_request": {"input": phase["history"]}}
    fingerprint = digest(request)
    prefix = "model-operations/saved-source-1/"
    _write(archive, prefix + "codex-request.json", request)
    _write(archive, prefix + "codex-dispatch.json", {"request_fingerprint": fingerprint})
    receipt = {"request_fingerprint": fingerprint, "returncode": 0, "redacted": False}
    for name in ("stdout", "stderr", "final"):
        receipt[name + "_base64"] = base64.b64encode(b"completed response").decode()
        receipt[name + "_sha256"] = sha256(b"completed response").hexdigest()
    _write(archive, prefix + "codex-response-receipt.json", receipt)
    _, _, cases = _load(archive, tmp_path / "successor")
    imported = cases[0]
    assert not imported.error_codes
    assert imported.private_metadata["source_crosswalk"]["phase_documents"]["source_view_ref"] == final_view.digest
    later = next(item for item in imported.evidence if item.id == row["evidence_id"])
    assert later.eligible_for_factual_pass and later.delivery_status == "full_delivery_verified"
    # A delivered result mismatch cannot add a journal's original to the case.
    _edit(archive, action["delivery_path"], lambda value: value.update(helper_result_digest="0" * 64), rehash=True)
    _, _, cases = _load(archive, tmp_path / "mismatched-delivery")
    assert cases[0].error_codes == ("source_delivery_binding_mismatch",)
