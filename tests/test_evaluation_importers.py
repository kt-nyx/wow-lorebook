"""Offline historical import: fixed inventory, exact views and source domains."""

from __future__ import annotations

import base64
import json
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256

import pytest
from test_guide_review import ReviewRun, fixture
from test_research_captures import capture

from pipeline.evaluation.importers import import_archives
from pipeline.evaluation.store import CaseStore
from pipeline.research.capture_library import CaptureBinding, reader_view_digest
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.guide_review import (
    guide_review_views,
    review_guide,
    source_review_packet_projection,
)
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.wire import compact_source_records


def _write(root, path, value):
    data = value.encode("utf-8") if isinstance(value, str) else canonical_bytes(value)
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return sha256(data).hexdigest()


@pytest.fixture
def archive(tmp_path):
    """Minimal synthetic historical archive with real capture-bound originals.

    The synthetic old grade is preserved; it is not evidence that this fixture's
    manuscript is semantically supported by its deliberately small source.
    """
    root = tmp_path / "archive"
    draft, selection, plan, basis, eid = fixture(tmp_path / "fixture")
    run = ReviewRun(eid)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    page_id = selection.page_id
    objects = CaptureStore(root / "sources/objects")
    original = capture(objects)
    objects.put_capture(original)
    view = SourceView(capture_digests=(original.digest,))
    objects.put_view(view)
    original_text = original.blocks[0].text
    source_row = dict(evidence_id=eid, document_id="saved-doc", text=original_text,
                      pointer_status="resolved", block_index=0, start=0, end=len(original_text),
                      context_spans=[{"kind": "qualifier", "text": "Exact retained context"}])
    packet = deepcopy(run.calls[0][2])
    packet.pop("source_pointer_definitions", None)
    # Restore the original metadata first; this fixture has no hidden metadata
    # pointer dictionary occurrences in its source-selection payload.
    audit = run.saved[packet.pop("source_review_metadata_audit")["artifact_path"]]
    for occurrence in audit["source_pointer_occurrences"]:
        owner = packet
        for key in occurrence["path"][:-1]:
            owner = owner[key]
        owner[occurrence["path"][-1]] = occurrence["value"]
    if "source_selection" in audit:
        packet["source_selection"] = audit["source_selection"]
    packet["source_records"] = compact_source_records([source_row])
    result = replace(result, source_packet_sha256=digest(packet))
    source_path = result.phase_paths[0]
    audit_path = "editorial/source-audit.json"
    projected, audit = source_review_packet_projection(packet, audit_path=audit_path)
    phase = dict(header={"model_operation_id": "saved-source-1", "input_hashes": {
        "packet": digest({"packet": projected, "prior_history": None, "authorized_registry_corrections": None})}},
        history=[{"role": "user", "content": canonical_bytes(projected).decode("utf-8")}],
        payload=result.source_review.model_dump(mode="json"), offered_evidence_ids=[eid], source_reads=[])
    frozen = {"code": "synthetic-build", "configuration": {"test": True}}
    phase["header"]["input_hashes"].update(configuration=digest(frozen),
        source_view=reader_view_digest(view.digest, {original.digest: CaptureBinding().model_dump(mode="json")}))
    files = {}
    prefix = f"guides/{page_id}/revision-3"
    page_path, draft_path = prefix + "/page.json", prefix + "/prepared-draft.json"
    files[page_path] = draft.page.model_dump(mode="json")
    files[draft_path] = draft.model_dump(mode="json")
    views = {}
    combined = asdict(result)
    for item in combined["views"]:
        item["context"] = item["context"].model_dump(mode="json")
    combined["source_review"] = result.source_review.model_dump(mode="json")
    for item in combined["reader_reviews"]:
        item["review"] = item["review"].model_dump(mode="json")
    review_path = "editorial/combined-review.json"
    files[review_path] = combined
    files[source_path], files[audit_path] = phase, audit
    for saved in result.views:
        key = saved.key.removeprefix("view-")
        path = prefix + "/views/" + key
        files[path + ".json"], files[path + ".md"] = saved.display, saved.markdown
        views[key] = dict(json=path + ".json", formatted=path + ".md", sha256=saved.display_sha256)
    # This explicitly saved later draft must never become the selected page.
    files[f"guides/{page_id}/revision-99/page.json"] = {"unreviewed": True}
    hashes = {path: _write(root, path, value) for path, value in files.items()}
    frozen = {"code": "synthetic-build", "configuration": {"test": True}}
    _write(root, "run-manifest.json", dict(schema_version="research_run.v1", frozen=frozen,
                                          frozen_digest=digest(frozen), artifacts=hashes))
    snapshot_hash = _write(root, "source-view.json", dict(source_view_ref=view.digest,
        view_digest=phase["header"]["input_hashes"]["source_view"],
        bindings={original.digest: CaptureBinding().model_dump(mode="json")}, documents={"saved-doc": {
        "source_id": original.identity.source_id, "revision_id": original.identity.revision_key,
        "capture_digest": original.digest}}))
    _edit(root, "run-manifest.json", lambda value: value["artifacts"].update({"source-view.json": snapshot_hash}))
    _write(root, "guide-report.json", dict(schema_version="guide_preview_report.v2", route="research-guide-preview",
        pages={page_id: dict(page=page_path, prepared_draft=draft_path, review=review_path,
            page_sha256=draft.page_sha256, views=views, complete=False), "zone-missing": {"status": "unavailable"}}))
    return root


def _load(archive, output, **kwargs):
    collection = import_archives([archive], output, **kwargs)
    store = CaseStore(output, archives=collection.archives)
    return collection, store, store.collection_cases(collection.collection_id)


def _edit(root, path, change, *, rehash=False):
    value = json.loads((root / path).read_text(encoding="utf-8"))
    change(value)
    hashed = _write(root, path, value)
    if rehash:
        _edit(root, "run-manifest.json", lambda manifest: manifest["artifacts"].update({path: hashed}))


def test_selects_report_revision_keeps_all_contexts_missing_row_and_legacy(archive, tmp_path):
    collection, store, cases = _load(archive, tmp_path / "out")
    imported, missing = cases
    assert imported.selected_revision == "3"
    assert imported.completion.legacy_review == "pass"
    assert imported.completion.generation == "incomplete"
    assert imported.legacy_results[0].binding_status == "verified"
    assert len(imported.views) == 6
    assert all(view.authored_fields for view in imported.views)
    assert imported.private_metadata["unselected_manuscripts"][0].endswith("revision-99/page.json")
    assert missing.page_id == "zone-missing" and missing.completion.manuscript == "missing"
    assert imported.private_metadata["page_kind"] == "zone"
    assert "entry_situation" in imported.private_metadata["opening_frame"]
    assert "brief" not in imported.private_metadata["opening_frame"]
    assert _load(archive, tmp_path / "out")[0] == collection


def test_matching_compact_packet_is_capture_verified_without_claiming_request_delivery(archive, tmp_path):
    _, _, cases = _load(archive, tmp_path / "out")
    item = cases[0].evidence[0]
    assert item.verification == "verified"
    assert item.delivery_status == "starting_packet_verified"
    assert item.eligible_for_factual_pass
    assert item.qualifiers["context_spans"][0]["text"] == "Exact retained context"
    crosswalk = cases[0].private_metadata["source_crosswalk"]
    assert crosswalk["starting_packet"] == "verified" and crosswalk["actual_delivery"] == "unavailable"
    assert crosswalk["phase_envelope_sha256"] != crosswalk["precompaction_packet_sha256"]


def test_actual_request_receipt_is_checked_in_its_separate_domain(archive, tmp_path):
    manifest = json.loads((archive / "run-manifest.json").read_text())
    path = next(path for path in manifest["artifacts"] if path.endswith("-source.json"))
    phase = json.loads((archive / path).read_text(encoding="utf-8"))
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
    _, _, cases = _load(archive, tmp_path / "verified")
    assert cases[0].private_metadata["source_crosswalk"]["actual_delivery"] == "verified_request_prefix"
    _edit(archive, prefix + "codex-response-receipt.json", lambda value: value.update(request_fingerprint="0" * 64))
    _, _, cases = _load(archive, tmp_path / "unverified")
    assert cases[0].private_metadata["source_crosswalk"]["actual_delivery"] == "unverified"
    assert cases[0].evidence[0].delivery_status == "starting_packet_verified"


def test_membership_is_persisted_before_manuscript_reads(archive, tmp_path, monkeypatch):
    import pipeline.evaluation.importers as module

    def interrupted(archive_adapter, *args):
        collection = archive_adapter.store.get_collection("saved-guides")
        assert len(collection.case_ids) == 2
        assert all(case is None for case in archive_adapter.store.collection_cases("saved-guides"))
        raise RuntimeError("synthetic interruption")
    monkeypatch.setattr(module, "_import_case", interrupted)
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        import_archives([archive], tmp_path / "out")


def test_changed_renderer_preserves_historical_grade_and_disables_public_export(archive, tmp_path):
    def changed(page):
        return [replace(view, markdown=view.markdown + "\nChanged renderer") for view in guide_review_views(page)]
    _, _, cases = _load(archive, tmp_path / "out", renderer=changed)
    case = cases[0]
    assert case.completion.representation == "mismatch"
    assert case.legacy_results[0].binding_status == "verified"
    assert case.completion.legacy_review == "pass"
    assert all(not view.public_export_allowed for view in case.views)


@pytest.mark.parametrize("fault", ["view_hash", "stale_grade", "path_escape"])
def test_invalid_detail_retains_inventory_neighbor_and_safe_error(archive, tmp_path, fault):
    report = json.loads((archive / "guide-report.json").read_text())
    row = report["pages"]["zone-greenwood"]
    if fault == "view_hash":
        path = row["views"]["alliance-concealed"]["json"]
        (archive / path).write_text("{}")
    elif fault == "stale_grade":
        _edit(archive, row["review"], lambda value: value.update(page_sha256="0" * 64), rehash=True)
    else:
        _edit(archive, "guide-report.json", lambda value: value["pages"]["zone-greenwood"].update(page="../outside.json"))
    collection, _, cases = _load(archive, tmp_path / "out")
    assert len(collection.case_ids) == 2
    assert cases[0].completion.manuscript == "invalid" and cases[0].error_codes
    assert cases[1].completion.manuscript == "missing"


@pytest.mark.parametrize("schema,route", [("guide_preview_report.v2", "guess-route"), ("unknown.v1", None)])
def test_unknown_routes_are_recorded_errors(archive, tmp_path, schema, route):
    _edit(archive, "guide-report.json", lambda report: report.update(schema_version=schema, route=route))
    _, _, cases = _load(archive, tmp_path / "out")
    assert all(case.error_codes == ("unsupported_report_route",) for case in cases)


def test_saved_continuation_is_separate_adapter_and_missing_output_stays_missing(archive, tmp_path):
    def saved(report):
        report.pop("route")
        report["schema_version"] = "saved_pilot_diagnostic_report.v3"
    _edit(archive, "guide-report.json", saved)
    _, _, cases = _load(archive, tmp_path / "out")
    assert all(case.classification == "saved_research_continuation" for case in cases)
    assert cases[1].completion.manuscript == "missing"


def _saved_lineage(archive):
    checkpoint_hash = digest({"synthetic_external_checkpoint": "explicitly unavailable"})
    classification = "Synthetic saved research continuation"
    run_id = "synthetic-saved-continuation"

    def saved(report):
        report.pop("route")
        report.update(schema_version="saved_pilot_diagnostic_report.v3", classification=classification,
                      checkpoint_manifest_sha256=checkpoint_hash, run_id=run_id)
    _edit(archive, "guide-report.json", saved)
    lineage = dict(schema_version="saved_pilot_diagnostic_protocol.v3", classification=classification,
                   run_id=run_id, checkpoint_manifest_sha256=checkpoint_hash,
                   configuration={"synthetic": True}, candidate_snapshot_sha256="1" * 64)
    raw_hash = _write(archive, "checkpoint-lineage.json", lineage)
    _edit(archive, "run-manifest.json", lambda value: value["artifacts"].update({"checkpoint-lineage.json": raw_hash}))
    return checkpoint_hash


def test_saved_lineage_declaration_is_bound_without_claiming_external_manifest(archive, tmp_path):
    checkpoint_hash = _saved_lineage(archive)
    _, _, cases = _load(archive, tmp_path / "out")
    case = cases[0]
    assert case.completion.manuscript == "present" and case.completion.legacy_review == "pass"
    lineage = case.provenance["checkpoint_lineage"]
    assert lineage["binding_status"] == "verified_declaration"
    assert any(ref.path == "checkpoint-lineage.json" for ref in case.artifact_refs)
    assert lineage["artifact_ref"]["sha256"] == sha256((archive / "checkpoint-lineage.json").read_bytes()).hexdigest()
    assert lineage["raw_payload"]["checkpoint_manifest_sha256"] == checkpoint_hash
    assert case.provenance["external_checkpoint_manifest"]["verification"] == "unavailable"
    assert checkpoint_hash != case.provenance["current_run_manifest"]["raw_sha256"]
    assert checkpoint_hash != case.provenance["current_run_manifest"]["canonical_sha256"]


@pytest.mark.parametrize("field,value", [("checkpoint_manifest_sha256", "0" * 64),
    ("classification", "Different saved route"), ("schema_version", "unknown.v1"), ("run_id", "another-run")])
def test_saved_lineage_mismatch_fails_binding_and_retains_rows(archive, tmp_path, field, value):
    _saved_lineage(archive)
    _edit(archive, "checkpoint-lineage.json", lambda lineage: lineage.update({field: value}), rehash=True)
    _, _, cases = _load(archive, tmp_path / "out")
    assert all(case.error_codes == ("checkpoint_lineage_binding_mismatch",) for case in cases)
    assert cases[0].completion.manuscript == "invalid"


def test_unavailable_saved_lineage_keeps_valid_manuscript_and_grade(archive, tmp_path):
    _saved_lineage(archive)
    (archive / "checkpoint-lineage.json").unlink()
    _, _, cases = _load(archive, tmp_path / "out")
    assert cases[0].completion.manuscript == "present"
    assert cases[0].legacy_results[0].binding_status == "verified"
    assert cases[0].provenance["checkpoint_lineage"]["binding_status"] == "unavailable"
    assert cases[0].error_codes == ("checkpoint_lineage_unavailable",)
    assert cases[1].completion.manuscript == "missing"


def test_completion_axes_keep_source_reader_inventory_and_links_independent(archive, tmp_path):
    report = json.loads((archive / "guide-report.json").read_text())
    row = report["pages"]["zone-greenwood"]
    _edit(archive, row["review"], lambda value: value["reader_reviews"][0]["review"].update(disposition="revise"), rehash=True)
    _edit(archive, row["prepared_draft"], lambda value: value.update(status="links_pending", link_proposals_sha256=None), rehash=True)
    _, _, cases = _load(archive, tmp_path / "out")
    axes = cases[0].completion
    assert axes.source_review == "pass" and axes.newcomer_review == "revise"
    assert axes.legacy_review == "revise" and axes.linking == "incomplete"
    checked = cases[0].private_metadata["source_crosswalk"]["frozen_selection"]
    assert checked["binding_status"] == "verified"
    assert axes.section_coverage == ("complete" if checked["inventory_complete"] else "incomplete")
    assert axes.maps == axes.navigation == "not_assessed" and axes.execution == "unknown"
    assert cases[1].completion.source_review == cases[1].completion.newcomer_review == "missing"


def test_unverified_source_selection_does_not_claim_section_coverage(archive, tmp_path):
    manifest = json.loads((archive / "run-manifest.json").read_text())
    path = next(path for path in manifest["artifacts"] if path.endswith("-source.json"))
    _edit(archive, path, lambda value: value["header"]["input_hashes"].update(packet="0" * 64), rehash=True)
    _, _, cases = _load(archive, tmp_path / "out")
    assert cases[0].completion.section_coverage == "unknown"
    assert cases[0].completion.source_review == "pass"


def test_absent_historical_review_does_not_invent_reader_pass(archive, tmp_path):
    _edit(archive, "guide-report.json", lambda report: report["pages"]["zone-greenwood"].pop("review"))
    _, _, cases = _load(archive, tmp_path / "out")
    assert cases[0].completion.legacy_review == "missing"
    assert cases[0].completion.source_review == cases[0].completion.newcomer_review == "missing"


def test_unparseable_archive_has_error_row_and_collection_frozen_before_detail(archive, tmp_path, monkeypatch):
    (archive / "guide-report.json").write_text("{broken")
    collection, _, cases = _load(archive, tmp_path / "out")
    assert len(collection.case_ids) == 1
    assert cases[0].page_id is None and cases[0].error_codes == ("archive_report_unreadable",)


def test_bad_source_envelope_does_not_destroy_faithful_legacy_grade(archive, tmp_path):
    manifest = json.loads((archive / "run-manifest.json").read_text())
    path = next(path for path in manifest["artifacts"] if path.endswith("-source.json"))
    _edit(archive, path, lambda value: value["header"]["input_hashes"].update(packet="0" * 64), rehash=True)
    _, _, cases = _load(archive, tmp_path / "out")
    assert cases[0].legacy_results[0].binding_status == "verified"
    assert cases[0].evidence == ()
    assert cases[0].error_codes == ("source_phase_envelope_mismatch",)


@pytest.mark.parametrize("nested", [True, False])
def test_output_archive_overlap_refused_before_writes(archive, nested):
    output = archive / "output" if nested else archive.parent
    with pytest.raises(ValueError, match="must not overlap"):
        import_archives([archive], output)


def test_import_has_no_network_client_source_session_or_ledger_effects(archive, tmp_path, monkeypatch):
    import socket

    from pipeline.ai.codex_research_client import CodexResearchClient
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.tools import SourceSession

    def forbidden(*args, **kwargs):
        raise AssertionError("Offline import attempted runtime work")
    monkeypatch.setattr(socket, "socket", forbidden)
    for owner in (CodexResearchClient, CodexCampaignLedger, SourceSession):
        monkeypatch.setattr(owner, "__init__", forbidden)
    before = {str(path.relative_to(archive)): sha256(path.read_bytes()).hexdigest()
              for path in archive.rglob("*") if path.is_file()}
    _, _, cases = _load(archive, tmp_path / "out")
    assert cases[0].completion.manuscript == "present"
    assert before == {str(path.relative_to(archive)): sha256(path.read_bytes()).hexdigest()
                      for path in archive.rglob("*") if path.is_file()}
