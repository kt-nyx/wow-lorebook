"""Host receipt reconstruction never becomes literal model delivery."""
import base64
import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_evaluation_importers import _edit, _load, _write
from test_evaluation_importers import archive as archive

from pipeline.evaluation.importers import ImportProblem, _restore_packet
from pipeline.research.guide_delivery import original_delivery_receipt, packet_original_records
from pipeline.research.guide_review import source_review_packet_projection
from pipeline.research.runtime import canonical_bytes, digest


def projected_packet(archive):
    manifest = json.loads((archive / "run-manifest.json").read_bytes())
    path = next(name for name in manifest["artifacts"] if name.endswith("-source.json"))
    phase = json.loads((archive / path).read_bytes())
    packet = json.loads(phase["history"][0]["content"])
    audit_path = packet["source_review_metadata_audit"]["artifact_path"]
    audit = json.loads((archive / audit_path).read_bytes())
    original = _restore_packet(packet, audit)
    original["owner_input_handoff"] = {"schema_version": "guide_owner_handoff.v1",
        "owner_state_sha256": digest("unit prior owner"), "required_originals_sha256": digest("unit requirements"),
        "current_role_required_ids": [], "retained_required_ids_by_owner": {"prior": ["host-only-unread-id"]}}
    projected, audit = source_review_packet_projection(original, audit_path=audit_path)
    return path, phase, projected, audit, original


def test_real_source_projection_restores_host_receipt_without_changing_literal_receipt(archive):
    _, _, projected, audit, original = projected_packet(archive)
    before = deepcopy(projected)
    literals = packet_original_records(projected)
    restored = _restore_packet(projected, audit)
    assert restored == original and digest(restored) == audit["original_packet_digest"]
    assert "owner_input_handoff" not in projected and "owner_input_handoff" in restored
    assert projected == before and restored["source_records"] == projected["source_records"]
    assert original_delivery_receipt(packet_original_records(restored)) == original_delivery_receipt(literals)
    assert "host-only-unread-id" not in literals


@pytest.mark.parametrize("rehash_audit_reference", [False, True])
def test_tampered_host_receipt_fails_its_own_hash_domain(archive, rehash_audit_reference):
    _, _, projected, audit, _ = projected_packet(archive)
    audit["owner_input_handoff"]["owner_state_sha256"] = digest("unapproved owner replacement")
    if rehash_audit_reference:
        projected["source_review_metadata_audit"]["artifact_digest"] = digest(audit)
    expected = "source_original_packet_digest_mismatch" if rehash_audit_reference else "source_audit_digest_mismatch"
    with pytest.raises(ImportProblem, match=expected):
        _restore_packet(projected, audit)


def test_legacy_projection_without_handoff_receipt_keeps_its_old_digest(archive):
    manifest = json.loads((archive / "run-manifest.json").read_bytes())
    path = next(name for name in manifest["artifacts"] if name.endswith("-source.json"))
    phase = json.loads((archive / path).read_bytes())
    packet = json.loads(phase["history"][0]["content"])
    audit = json.loads((archive / packet["source_review_metadata_audit"]["artifact_path"]).read_bytes())
    assert "owner_input_handoff" not in audit
    restored = _restore_packet(packet, audit)
    assert "owner_input_handoff" not in restored
    assert digest(restored) == audit["original_packet_digest"]


def test_import_qualifies_exact_projected_native_prefix_not_host_id_directory(archive, tmp_path):
    path, phase, projected, audit, original = projected_packet(archive)
    phase["history"][0]["content"] = canonical_bytes(projected).decode()
    phase["header"]["input_hashes"]["packet"] = digest({"packet": projected,
        "prior_history": None, "authorized_registry_corrections": None})
    literal_receipt = original_delivery_receipt(packet_original_records(projected))
    phase["original_delivery"] = literal_receipt
    _edit(archive, path, lambda value: value.update(phase), rehash=True)
    _edit(archive, projected["source_review_metadata_audit"]["artifact_path"],
        lambda value: (value.clear(), value.update(audit)), rehash=True)
    _edit(archive, "editorial/combined-review.json",
        lambda value: value.update(source_packet_sha256=digest(original)), rehash=True)
    # Real fixture-native request/dispatch/response hashes bind exactly what the
    # synthetic model saw; they never contain the reconstructed full host receipt.
    request = {"operation_id": "saved-source-1", "host_request": {"input": phase["history"]}}
    fingerprint = digest(request)
    prefix = "model-operations/saved-source-1/"
    _write(archive, prefix + "codex-request.json", request)
    _write(archive, prefix + "codex-dispatch.json", {"request_fingerprint": fingerprint})
    receipt = {"request_fingerprint": fingerprint, "returncode": 0, "redacted": False}
    for name in ("stdout", "stderr", "final"):
        receipt[name + "_base64"] = base64.b64encode(b"synthetic completed response").decode()
        receipt[name + "_sha256"] = sha256(b"synthetic completed response").hexdigest()
    _write(archive, prefix + "codex-response-receipt.json", receipt)
    _, _, cases = _load(archive, tmp_path / "out")
    case = cases[0]
    assert not case.error_codes and len(case.evidence) == 1
    assert {item.id for item in case.evidence} == set(literal_receipt["evidence_ids"])
    assert "host-only-unread-id" not in {item.id for item in case.evidence}
    crosswalk = case.private_metadata["source_crosswalk"]
    assert crosswalk["starting_packet"] == "verified"
    assert crosswalk["actual_delivery"] == "verified_request_prefix"
    assert crosswalk["precompaction_packet_sha256"] == digest(original)
    assert case.completion.legacy_review == "pass"  # Synthetic grade remains unchanged.
    assert json.loads((archive / path).read_bytes())["history"] == request["host_request"]["input"]
