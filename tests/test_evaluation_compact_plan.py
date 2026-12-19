"""The assignment view binds canonical plans through delivered original pointers."""

from __future__ import annotations

import base64
import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_evaluation_importers import _edit, _load, _write
from test_evaluation_importers import archive as archive
from test_research_captures import capture, pointer

from pipeline.contracts.models import SourcePointer
from pipeline.evaluation.importers import ImportProblem, _restore_assignment_plan, _restore_packet
from pipeline.evaluation.models import OriginalEvidence
from pipeline.research.captures import CaptureStore
from pipeline.research.guide_authoring import PreparedDraft
from pipeline.research.guide_delivery import original_delivery_receipt, packet_original_records
from pipeline.research.guide_review import source_review_packet_projection
from pipeline.research.runtime import canonical_bytes, digest


def _compact(full, ids, single):
    value = deepcopy(full)
    for chapter, evidence_ids in zip(value["plan"]["chapters"], ids, strict=True):
        del chapter["source_refs"]
        chapter["source_evidence_ids"] = evidence_ids
    del value["single_chapter_sources"]
    value["single_chapter_evidence_ids"] = single
    if full["mode"] == "core_prose_diagnostic":
        del value["gaps"]
    return value


@pytest.fixture
def plans(archive):
    report = json.loads((archive / "guide-report.json").read_bytes())
    row = report["pages"]["zone-greenwood"]
    prepared = PreparedDraft.model_validate_json((archive / row["prepared_draft"]).read_bytes())
    review = json.loads((archive / row["review"]).read_bytes())
    phase = json.loads((archive / review["phase_paths"][0]).read_bytes())
    packet = json.loads(phase["history"][0]["content"])
    audit = json.loads((archive / packet["source_review_metadata_audit"]["artifact_path"]).read_bytes())
    full = _restore_packet(packet, audit)["chapter_plan"]
    originals = []
    for number in range(2):
        text = f"Original passage {number}"
        fingerprint = sha256(text.encode()).hexdigest()
        source = SourcePointer(source_id=f"mw:test:{number}", revision_id=f"mw:{number}",
            locator=f"capture:{digest(number)}/block:0:0:{len(text)}", excerpt_hash="sha256:" + fingerprint)
        originals.append(OriginalEvidence(id=f"ev-{number}", kind="original", text=text,
            text_sha256=fingerprint, pointer=source, verification="verified", delivery_status="starting_packet_verified"))
    first = deepcopy(full["plan"]["chapters"][0])
    second = deepcopy(first)
    second["id"] = "second-chapter"
    first["source_refs"] = [item.pointer.model_dump(mode="json") for item in originals]
    second["source_refs"] = [originals[1].pointer.model_dump(mode="json")]
    full["plan"]["chapters"] = [first, second]
    full["single_chapter_sources"] = [originals[0].pointer.model_dump(mode="json")]
    full["plan_sha256"] = digest(full["plan"])
    prepared = prepared.model_copy(update={"plan_sha256": full["plan_sha256"]})
    assignment = {"assignment": {"schema_version": "guide_source_review_assignment.v1", "original_chapter_plan": full}}
    compact = _compact(full, [["ev-0", "ev-0", "ev-1"], ["ev-1"]], ["ev-0", "ev-0"])
    return compact, assignment, prepared, originals


@pytest.mark.parametrize("core", [False, True])
def test_inverse_preserves_every_field_and_first_occurrence_pointer_order(plans, core):
    compact, audit, prepared, originals = plans
    if core:
        audit["assignment"]["original_chapter_plan"]["mode"] = "core_prose_diagnostic"
        compact["mode"] = "core_prose_diagnostic"
        del compact["gaps"]
        prepared = prepared.model_copy(update={"mode": "core_prose_diagnostic"})
    before = deepcopy((compact, audit, originals))
    assert _restore_assignment_plan(compact, audit, prepared, originals) == audit["assignment"]["original_chapter_plan"]
    assert (compact, audit, originals) == before


@pytest.mark.parametrize("fault", ["missing", "schema", "default", "plan", "hash", "selection", "mode"])
def test_canonical_audit_requires_complete_selected_plan(plans, fault):
    compact, audit, prepared, originals = plans
    full = audit["assignment"]["original_chapter_plan"]
    if fault == "missing":
        del audit["assignment"]
    elif fault == "schema":
        audit["assignment"]["schema_version"] = "unknown.v2"
    elif fault == "default":
        del full["single_chapter_justification"]
    elif fault == "plan":
        full["plan"]["chapters"][0]["purpose"] = "Changed canonical purpose"
    elif fault == "hash":
        full["plan_sha256"] = digest("other")
    elif fault == "selection":
        full["selection_sha256"] = digest("other")
    else:
        full["mode"] = "core_prose_diagnostic"
    with pytest.raises(ImportProblem, match="source_compact_plan_binding_mismatch"):
        _restore_assignment_plan(compact, audit, prepared, originals)


@pytest.mark.parametrize("fault", ["mixed", "extra", "plan_extra", "chapter_extra", "removed", "order", "id",
                                  "purpose", "developments", "gaps", "single"])
def test_compact_shape_and_all_nonreference_content_remain_bound(plans, fault):
    compact, audit, prepared, originals = plans
    chapter = compact["plan"]["chapters"][0]
    if fault == "mixed":
        chapter["source_refs"] = []
    elif fault == "extra":
        compact["unknown"] = True
    elif fault == "plan_extra":
        compact["plan"]["unknown"] = True
    elif fault == "chapter_extra":
        chapter["unknown"] = True
    elif fault == "removed":
        del chapter["purpose"]
    elif fault == "order":
        compact["plan"]["chapters"].reverse()
    elif fault == "id":
        chapter["id"] = "other"
    elif fault == "purpose":
        chapter["purpose"] = "Changed reviewer instruction"
    elif fault == "developments":
        chapter["developments"].append("Additional reviewer instruction")
    elif fault == "gaps":
        del compact["gaps"]
    else:
        compact["single_chapter_evidence_ids"] = ["ev-1"]
    with pytest.raises(ImportProblem, match="source_compact_plan_binding_mismatch"):
        _restore_assignment_plan(compact, audit, prepared, originals)


@pytest.mark.parametrize("fault", ["missing", "unverified", "context", "not_delivered", "order", "source_id",
                                  "revision_id", "locator", "duplicate_identity"])
def test_reference_ids_require_exact_eligible_delivered_pointers(plans, fault):
    compact, audit, prepared, originals = plans
    if fault == "missing":
        compact["plan"]["chapters"][0]["source_evidence_ids"] = ["host-only-id"]
    elif fault == "order":
        compact["plan"]["chapters"][0]["source_evidence_ids"] = ["ev-1", "ev-0"]
    elif fault in {"unverified", "context", "not_delivered"}:
        updates = ({"verification": "unverified"} if fault == "unverified" else
                   {"kind": "context", "verification": "unverified", "pointer": None} if fault == "context" else
                   {"delivery_status": "not_delivered"})
        originals[0] = originals[0].model_copy(update=updates)
    else:
        # Same exact text/hash is insufficient when source identity or range differs.
        field = "locator" if fault == "duplicate_identity" else fault
        replacement = originals[0].pointer.model_copy(update={field: "other-source"})
        changed = originals[0].model_copy(update={"pointer": replacement})
        if fault == "duplicate_identity":
            originals.append(changed)
        else:
            originals[0] = changed
    with pytest.raises(ImportProblem, match="source_compact_plan_binding_mismatch"):
        _restore_assignment_plan(compact, audit, prepared, originals)


@pytest.mark.parametrize("fault", [False, True])
def test_actual_compact_archive_admits_only_after_whole_inverse(archive, tmp_path, fault):
    report = json.loads((archive / "guide-report.json").read_bytes())
    row = report["pages"]["zone-greenwood"]
    review = json.loads((archive / row["review"]).read_bytes())
    path = review["phase_paths"][0]
    phase = json.loads((archive / path).read_bytes())
    packet = json.loads(phase["history"][0]["content"])
    audit_path = packet["source_review_metadata_audit"]["artifact_path"]
    prior_audit = json.loads((archive / audit_path).read_bytes())
    original = _restore_packet(packet, prior_audit)
    full = deepcopy(original["chapter_plan"])
    source = capture(CaptureStore(archive / "sources/objects"))
    ref = pointer(source, 0, len(source.blocks[0].text)).model_dump(mode="json")
    for chapter in full["plan"]["chapters"]:
        chapter["source_refs"] = [ref]
    full["single_chapter_sources"] = [ref]
    full["plan_sha256"] = digest(full["plan"])
    eid = phase["offered_evidence_ids"][0]
    compact = _compact(full, [[eid] for _ in full["plan"]["chapters"]], [eid])
    if fault:
        compact["plan"]["chapters"][0]["purpose"] = "Changed compact purpose"
    original["chapter_plan"] = compact
    original["owner_input_handoff"] = {"schema_version": "guide_owner_handoff.v1",
        "retained_required_ids_by_owner": {"prior": ["host-only-id"]}}
    projected, audit = source_review_packet_projection(original, audit_path=audit_path,
        assignment_audit={"schema_version": "guide_source_review_assignment.v1", "original_chapter_plan": full})
    phase["history"][0]["content"] = canonical_bytes(projected).decode()
    phase["header"]["input_hashes"]["packet"] = digest({"packet": projected,
        "prior_history": None, "authorized_registry_corrections": None})
    phase["original_delivery"] = original_delivery_receipt(packet_original_records(projected))
    _edit(archive, path, lambda value: value.update(phase), rehash=True)
    _edit(archive, audit_path, lambda value: (value.clear(), value.update(audit)), rehash=True)
    _edit(archive, row["prepared_draft"], lambda value: value.update(plan_sha256=full["plan_sha256"]), rehash=True)
    _edit(archive, row["review"], lambda value: value.update(plan_sha256=full["plan_sha256"],
        source_packet_sha256=digest(original)), rehash=True)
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
    case = _load(archive, tmp_path / "out")[2][0]
    crosswalk = case.private_metadata["source_crosswalk"]
    if fault:
        assert case.error_codes == ("source_compact_plan_binding_mismatch",)
        assert not case.evidence and crosswalk["starting_packet"] == "unverified"
        assert crosswalk["actual_delivery"] == "unavailable"
    else:
        assert not case.error_codes and len(case.evidence) == 1
        assert case.evidence[0].id == eid and case.evidence[0].eligible_for_factual_pass
        assert crosswalk["actual_delivery"] == "verified_request_prefix"
        assert crosswalk["precompaction_packet_sha256"] == digest(original)
        assert "host-only-id" not in {item.id for item in case.evidence}
    assert case.completion.legacy_review == "pass"  # Preserved synthetic grade, not new approval.
    assert json.loads((archive / path).read_bytes())["history"] == request["host_request"]["input"]
