"""Correction imports preserve exact child lineage and inherited source scope."""

from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import sha256

import pytest
from test_evaluation_importers import _edit, _load, _write
from test_evaluation_importers import archive as archive
from test_guide_correction_contracts import correction as correction

from pipeline.evaluation.importers import CORRECTION_ROUTE, IMPORT_PROFILE
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideCorrectionCheckResult,
    GuideDecisionSuccessor,
)
from pipeline.research.runtime import digest
from pipeline.research.stage import ResearchConfiguration


def correction_archive(root, original):
    report = json.loads((root / "guide-report.json").read_bytes())
    page_id, row = next(iter(report["pages"].items()))
    config = asdict(ResearchConfiguration(publication_format="guide-v2"))
    request = original.model_copy(update={"page_id": page_id, "parent_page_sha256": row["page_sha256"],
        "execution": original.execution.model_copy(update={"configuration": config, "output_path": str(root)})})
    lineage = {"schema_version": "guide_correction_lineage.v1", "root_run_id": request.correction_root_run_id,
        "root_manifest_raw_sha256": request.root_manifest.raw_sha256, "parent_run_id": request.parent_run_id,
        "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256, "page_id": page_id,
        "request_sha256": digest(request.model_dump(mode="json")), "import_specification_sha256": digest("import"),
        "claim_sha256": digest("claim"), "absolute_deadline_unix": request.execution.absolute_deadline_unix}
    manifest = json.loads((root / "run-manifest.json").read_bytes())
    manifest["frozen"].update(run_id=request.execution.child_run_id, configuration=config,
                               guide_correction_lineage=lineage)
    manifest["frozen_digest"] = digest(manifest["frozen"])
    owner_path = "correction/checks/owner.json"
    owner_hash = _write(root, owner_path, {"status": "passed", "scope": "synthetic owned decision"})
    owner = GuideArtifactBinding(root_id="child", path=owner_path, raw_sha256=owner_hash,
        canonical_payload_sha256=digest({"status": "passed", "scope": "synthetic owned decision"}))
    checks = tuple(GuideCorrectionCheckResult(check=name, status="passed" if name == "owner_validation" else "missing",
        artifact=owner if name == "owner_validation" else None) for name in request.required_checks)
    successor = GuideDecisionSuccessor(request_sha256=lineage["request_sha256"],
        import_specification_sha256=lineage["import_specification_sha256"], parent_run_id=request.parent_run_id,
        correction_root_run_id=request.correction_root_run_id, child_run_id=request.execution.child_run_id,
        page_id=page_id, owner=request.owner, kind=request.kind, owner_decision="accepted", selected_result="successor",
        changes=(), preserved_records=request.preserved_records, source_additions=(), reuse_receipts=(),
        output_artifacts=(), checks=checks, prose_changed=False, binding_only_revalidation=False)
    manifest["artifacts"].update({owner_path: owner_hash,
        "correction/request.json": _write(root, "correction/request.json", request.model_dump(mode="json")),
        "correction/successor.json": _write(root, "correction/successor.json", successor.model_dump(mode="json"))})
    # This fixture retains an earlier reader's evidence identity in a child view.
    # Source verification authenticates its literal range and capture membership,
    # rather than renaming that identity under the current reader digest.
    for path in list(manifest["artifacts"]):
        if path.endswith("-source.json"):
            phase = json.loads((root / path).read_bytes())
            phase["header"]["input_hashes"]["configuration"] = manifest["frozen_digest"]
            manifest["artifacts"][path] = _write(root, path, phase)
    report.update(schema_version="guide_correction_report.v1", route=CORRECTION_ROUTE,
        run_id=request.execution.child_run_id, frozen_digest=manifest["frozen_digest"], lineage=lineage,
        complete=False, status="incomplete", human_approval=False,
        correction_receipt="correction/successor.json", pages={page_id: row})
    manifest["artifacts"]["guide-report.json"] = _write(root, "guide-report.json", report)
    _write(root, "run-manifest.json", manifest)
    return request


def test_correction_import_preserves_route_lineage_originals_views_and_raw_judgments(archive, correction, tmp_path, monkeypatch):
    import socket

    from pipeline.ai.codex_research_client import CodexResearchClient
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.tools import SourceSession

    request = correction_archive(archive, correction[0])
    raw_review = json.loads((archive / "guide-report.json").read_bytes())["pages"][request.page_id]["review"]
    original_review = json.loads((archive / raw_review).read_bytes())
    before = {path: sha256(path.read_bytes()).hexdigest() for path in archive.rglob("*") if path.is_file()}

    def forbidden(*args, **kwargs):
        pytest.fail("Correction import must remain offline and must not reopen runtime")

    monkeypatch.setattr(socket, "socket", forbidden)
    for owner in (CodexResearchClient, CodexCampaignLedger, SourceSession):
        monkeypatch.setattr(owner, "__init__", forbidden)
    collection, _, cases = _load(archive, tmp_path / "correction-collection")
    case = cases[0]
    assert len(collection.case_ids) == 1
    assert case.route == CORRECTION_ROUTE and case.classification == "saved_research_continuation"
    assert case.provenance["correction_lineage"]["binding_status"] == "verified"
    assert case.provenance["correction_lineage"]["declaration"]["parent_run_id"] == request.parent_run_id
    assert case.provenance["correction_lineage"]["external_parent_manifest"]["verification"] == "unavailable"
    assert case.error_codes == () and len(case.views) == 6
    assert case.completion.evidence == "verified" and case.evidence[0].eligible_for_factual_pass
    assert case.legacy_results[0].raw_payload == original_review
    assert case.completion.generation == "incomplete" and case.completion.publication == "pending"
    assert before == {path: sha256(path.read_bytes()).hexdigest() for path in before}
    assert _load(archive, tmp_path / "correction-collection")[0] == collection
    assert IMPORT_PROFILE["schema_version"] == "guide_archive_import.v6"


@pytest.mark.parametrize("defect", ["lineage", "request", "receipt", "report-unmanifested"])
def test_unverified_correction_authority_keeps_inventory_without_content_failure(archive, correction, tmp_path, defect):
    correction_archive(archive, correction[0])
    if defect == "lineage":
        _edit(archive, "guide-report.json", lambda value: value["lineage"].update(parent_run_id="wrong-parent"), rehash=True)
    elif defect == "request":
        _edit(archive, "correction/request.json", lambda value: value.update(depiction_key="changed"), rehash=True)
    elif defect == "receipt":
        _edit(archive, "correction/successor.json", lambda value: value.update(request_sha256="f" * 64), rehash=True)
    else:
        _edit(archive, "run-manifest.json", lambda value: value["artifacts"].pop("guide-report.json"))
    _, _, cases = _load(archive, tmp_path / "out")
    assert len(cases) == 1 and cases[0].page_id is not None
    assert cases[0].error_codes == ("correction_lineage_unverified",)
    assert cases[0].completion.source_review == "unknown"
    assert cases[0].completion.publication == "not_assessed"


def test_correction_missing_source_header_is_access_failure_not_prose_grade(archive, correction, tmp_path):
    correction_archive(archive, correction[0])
    manifest = json.loads((archive / "run-manifest.json").read_bytes())
    path = next(path for path in manifest["artifacts"] if path.endswith("-source.json"))
    _edit(archive, path, lambda value: value["header"]["input_hashes"].update(source_view="f" * 64), rehash=True)
    _, _, cases = _load(archive, tmp_path / "out")
    case = cases[0]
    assert case.completion.manuscript == "present" and case.completion.evidence == "unavailable"
    assert case.error_codes == ("source_phase_view_chain_incomplete",)
    assert case.completion.legacy_review == "pass" and case.legacy_results[0].raw_payload


def test_missing_corrected_manuscript_stays_in_denominator_without_selecting_old_file(archive, correction, tmp_path):
    request = correction_archive(archive, correction[0])
    _edit(archive, "guide-report.json", lambda value: value["pages"].update({request.page_id: {
        "complete": False, "status": "incomplete"}}), rehash=True)
    collection, _, cases = _load(archive, tmp_path / "out")
    assert len(collection.case_ids) == 1 and len(cases) == 1
    case = cases[0]
    assert case.page_id == request.page_id and case.route == CORRECTION_ROUTE
    assert case.completion.manuscript == "missing" and case.completion.generation == "incomplete"
    assert case.completion.evidence == "unavailable" and case.legacy_results == ()
    assert case.provenance["correction_lineage"]["binding_status"] == "verified"
