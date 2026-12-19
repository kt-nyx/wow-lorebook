"""Catalog contracts and exact selections; runtime/source fixture coverage follows."""
from pathlib import Path

import pytest

from pipeline.addon.guide_catalog import (
    AuthoringReceiptV2,
    GuideCatalogRequestV1,
    guide_catalog_request_from_run,
    prepare_guide_catalog,
    verify_guide_authoring_receipt,
)
from pipeline.research.guide_authoring_artifacts import GuideOutputReferenceV1, GuidePageProgressV1
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.runtime import canonical_bytes, digest


def _reference(path: str) -> GuideArtifactBinding:
    return GuideArtifactBinding(root_id="selected-run", path=path,
        raw_sha256="0" * 64, canonical_payload_sha256=None)


def _selection_archive(root: Path) -> tuple[GuideOutputReferenceV1, GuideOutputReferenceV1]:
    """Factory-only fixture: opaque saved refs are not a source qualification."""
    from hashlib import sha256

    root.mkdir()
    old = GuideOutputReferenceV1(saved=_reference("saved/old.json"), authoring=_reference("author/old.json"))
    new = GuideOutputReferenceV1(saved=_reference("saved/new.json"), authoring=_reference("author/new.json"))
    progress = GuidePageProgressV1(page_id="zone-test", saved_outputs=[old, new], selected_output=old,
        completed_review=_reference("review/old.json"), latest_stage="writer_stopped")
    frozen = {"run_id": "research-codex-catalog-fixture"}
    payloads = {
        "source_manifest.json": [dict(entity_id="zone-test", entity_type="zone"),
            dict(entity_id="instance-test", entity_type="instance", parent_zone_id="zone-test")],
        "runtime-state.json": {"schema_version": "research_runtime.v1", "state": "incomplete",
            "configuration_hash": digest(frozen)},
        "guide-report.json": {"run_id": "research-codex-catalog-fixture", "status": "incomplete", "pages": {
            "zone-test": {"selected_output": old.model_dump(mode="json")}}},
        "progress.json": progress.model_dump(mode="json"),
    }
    hashes = {}
    for name, value in payloads.items():
        raw = canonical_bytes(value)
        (root / name).write_bytes(raw)
        if name != "runtime-state.json":
            hashes[name] = sha256(raw).hexdigest()
    (root / "run-manifest.json").write_bytes(canonical_bytes({"schema_version": "research_run.v1",
        "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": hashes,
        "guide_page_progress": {"zone-test": "progress.json"}}))
    return old, new


def test_factory_retains_required_missing_child_and_separates_newer_candidate(tmp_path):
    old, new = _selection_archive(tmp_path / "source")
    request = guide_catalog_request_from_run(tmp_path / "source")
    assert request.expected_pages == {"zone-test": "zone", "instance-test": "instance"}
    assert [(edge.zone_id, edge.instance_id) for edge in request.required_internal_links] == [("zone-test", "instance-test")]
    selected = request.pages["zone-test"]
    assert selected.selected_output == old and selected.newer_candidate == new
    assert selected.completed_review == _reference("review/old.json")
    assert request.pages["instance-test"].unavailable_reason == "Expected page has no saved manuscript"
    assert request.interface > 0


@pytest.mark.parametrize("fault", ["missing_row", "duplicate_edge", "wrong_kind", "two_parents"])
def test_request_rejects_lost_denominator_or_ambiguous_navigation(tmp_path, fault):
    _selection_archive(tmp_path / "source")
    value = guide_catalog_request_from_run(tmp_path / "source").model_dump(mode="json")
    if fault == "missing_row":
        value["pages"].pop("instance-test")
    elif fault == "duplicate_edge":
        value["required_internal_links"] *= 2
    elif fault == "wrong_kind":
        value["pages"]["instance-test"]["kind"] = "zone"
    else:
        value["expected_pages"]["zone-second"] = "zone"
        value["pages"]["zone-second"] = None
        value["required_internal_links"].append({"zone_id": "zone-second", "instance_id": "instance-test"})
    with pytest.raises(ValueError):
        GuideCatalogRequestV1.model_validate_json(canonical_bytes(value))


def test_receipt_cannot_call_missing_pages_or_partial_runtime_qualified():
    ref = {"path": "request.json", "sha256": "0" * 64}
    value = dict(catalog_id="test", complete=True, expected_pages={"zone-test": "zone"},
        required_internal_links=[], catalog_request=ref, artifact_map=ref,
        pages={"zone-test": dict(kind="zone", generation="missing", source_qualification="unverified",
            content_review="unreviewed", link_state="missing")}, bundle_path=None, bundle_sha256=None,
        runtime_sha256=None, runtime_profile=None, runtime_interactions=None, issues=[])
    with pytest.raises(ValueError, match="Qualified catalog"):
        AuthoringReceiptV2.model_validate_json(canonical_bytes(value))
    value.update(complete=False, bundle_path="bundle")
    with pytest.raises(ValueError, match="supplied together"):
        AuthoringReceiptV2.model_validate_json(canonical_bytes(value))


def test_factory_preserves_valid_existing_run_identifier_and_rejects_escape(tmp_path):
    from hashlib import sha256

    source = tmp_path / "source"
    _selection_archive(source)
    manifest = __import__("json").loads((source / "run-manifest.json").read_bytes())
    report = __import__("json").loads((source / "guide-report.json").read_bytes())
    identifier = "research-codex-Example_v2.1"
    manifest["frozen"]["run_id"] = report["run_id"] = identifier
    raw = canonical_bytes(report)
    (source / "guide-report.json").write_bytes(raw)
    manifest["artifacts"]["guide-report.json"] = sha256(raw).hexdigest()
    manifest["frozen_digest"] = digest(manifest["frozen"])
    (source / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    runtime = __import__("json").loads((source / "runtime-state.json").read_bytes())
    runtime["configuration_hash"] = manifest["frozen_digest"]
    (source / "runtime-state.json").write_bytes(canonical_bytes(runtime))
    request = guide_catalog_request_from_run(source)
    assert request.catalog_id == identifier
    for field, value in (("catalog_id", "../escape"), ("expected_pages", {"../page": "zone"})):
        changed = request.model_dump(mode="json")
        changed[field] = value
        if field == "expected_pages":
            changed["pages"] = {"../page": None}
        with pytest.raises(ValueError):
            GuideCatalogRequestV1.model_validate_json(canonical_bytes(changed))


def test_missing_catalog_prepares_inspection_with_pending_human_review(tmp_path):
    import json

    request = GuideCatalogRequestV1(catalog_id="empty-preview", interface=110200,
        expected_pages={"zone-test": "zone", "instance-test": "instance"},
        required_internal_links=[{"zone_id": "zone-test", "instance_id": "instance-test"}],
        pages={"zone-test": None, "instance-test": None})
    path = prepare_guide_catalog(request, tmp_path / "inspection")
    receipt = verify_guide_authoring_receipt(path)
    assert not receipt.complete and receipt.bundle_path is None
    assert set(receipt.pages) == set(request.expected_pages)
    assert all(row.generation == "missing" for row in receipt.pages.values())
    human = json.loads((path.parent / "human-review.json").read_bytes())
    assert all(set(row["criteria"].values()) == {"pending"} for row in human["pages"].values())
    assert all(view["disposition"] == "pending" for row in human["pages"].values() for view in row["views"].values())


def test_incomplete_archives_keep_full_manifest_and_verify_after_original_unavailable(tmp_path):
    import json

    source = tmp_path / "source"
    _selection_archive(source)
    original = {str(path.relative_to(source)): path.read_bytes() for path in source.rglob("*") if path.is_file()}
    request = guide_catalog_request_from_run(source)
    receipt_path = prepare_guide_catalog(request, tmp_path / "inspection")
    receipt = verify_guide_authoring_receipt(receipt_path)
    assert not receipt.complete and receipt.bundle_path is None
    assert len(receipt.pages) == 2
    mapping = json.loads((receipt_path.parent / "artifact-map.json").read_bytes())
    roots = mapping["pages"]["zone-test"]
    assert roots and set(original) <= roots[0]["files"].keys()
    assert all((source / relative).read_bytes() == content for relative, content in original.items())
    source.rename(tmp_path / "original-unavailable")
    moved = tmp_path / "moved"
    receipt_path.parent.rename(moved)
    assert verify_guide_authoring_receipt(moved / receipt_path.name) == receipt
    copied = moved / roots[0]["copied_root"] / "progress.json"
    copied.write_bytes(copied.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Retained catalog proof artifact changed"):
        verify_guide_authoring_receipt(moved / receipt_path.name)


@pytest.mark.parametrize("fault", ["active", "foreign_frozen", "unknown_runtime"])
def test_direct_request_rechecks_exact_terminal_runtime_before_qualifying(tmp_path, fault):
    import json

    source = tmp_path / "source"
    _selection_archive(source)
    request = guide_catalog_request_from_run(source)
    state = json.loads((source / "runtime-state.json").read_bytes())
    if fault == "active":
        state["state"] = "researching"
    elif fault == "foreign_frozen":
        state["configuration_hash"] = "f" * 64
    else:
        state["schema_version"] = "invented_terminal.v1"
    (source / "runtime-state.json").write_bytes(canonical_bytes(state))
    with pytest.raises(ValueError, match="terminal generation|exact frozen"):
        guide_catalog_request_from_run(source)
    path = prepare_guide_catalog(request, tmp_path / "inspection")
    receipt = verify_guide_authoring_receipt(path)
    assert not receipt.complete and receipt.bundle_path is None
    assert set(receipt.pages) == set(request.expected_pages)
    assert all(row.source_qualification == "unverified" for row in receipt.pages.values())
    assert any("terminal generation" in issue or "exact frozen" in issue for issue in receipt.issues)


def selected_old_cold_variant(prepared_package: Path, destination: Path):
    """Use real copied native proof; add only an unqualified newer saved candidate.

    Original producer identities stay unchanged. The new saved page deliberately
    has no qualified authoring record: a failed save must not borrow the selected
    older page's seven reviews. No native phase is generated or substituted.
    """
    import json
    import shutil
    from hashlib import sha256

    from pipeline.addon.guide_catalog import GuideArtifactMapV1, _copied_page, _page_artifacts
    from pipeline.research.guide_authoring_artifacts import GuideSavedViewV1, SavedGuideOutputV1

    request = GuideCatalogRequestV1.model_validate_json((prepared_package / "catalog-request.json").read_bytes())
    mapping = GuideArtifactMapV1.model_validate_json((prepared_package / "artifact-map.json").read_bytes())
    page_id = next(key for key, kind in request.expected_pages.items() if kind == "zone")
    selected = request.pages[page_id]
    assert selected is not None and selected.selected_output is not None and selected.completed_review is not None
    destination.mkdir()
    shutil.copytree(prepared_package / "retained", destination / "retained")
    records = mapping.pages[page_id]
    producer = next(row for row in records if row.root_id == selected.run_manifest.root_id
        and row.original_root == selected.source_run)
    archive = destination / producer.copied_root
    manifest = json.loads((archive / "run-manifest.json").read_bytes())
    root_id = selected.run_manifest.root_id

    def store(relative, value, *, manifested=True):
        path = archive / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_bytes(value))
        raw_hash = sha256(path.read_bytes()).hexdigest()
        if manifested:
            manifest["artifacts"][relative] = raw_hash
        return GuideArtifactBinding(root_id=root_id, path=relative, raw_sha256=raw_hash,
            canonical_payload_sha256=digest(value))

    old = SavedGuideOutputV1.model_validate_json((archive / selected.selected_output.saved.path).read_bytes())
    old_page = json.loads((archive / old.page.path).read_bytes())
    candidate_page = {**old_page, "name": old_page["name"] + " (unreviewed candidate)"}
    from pipeline.addon.guide_catalog import _public_page
    projected = _page_artifacts(archive / "failed-candidate", page_id,
        _public_page(page_id, "zone", candidate_page), write=True)

    def candidate_binding(reference):
        relative = "failed-candidate/" + reference.path
        raw = (archive / relative).read_bytes()
        manifest["artifacts"][relative] = sha256(raw).hexdigest()
        return GuideArtifactBinding(root_id=root_id, path=relative, raw_sha256=sha256(raw).hexdigest(),
            canonical_payload_sha256=digest(json.loads(raw)) if relative.endswith(".json") else None)

    prepared = json.loads((archive / old.prepared_draft.path).read_bytes())
    prepared.update(page=candidate_page, page_sha256=digest(candidate_page), status="links_pending")
    saved = old.model_copy(update={"revision_key": "newer-failed-candidate",
        "prepared_draft": store("failed-candidate/prepared.json", prepared),
        "page": candidate_binding(projected["page"]), "page_sha256": digest(candidate_page),
        "views": {key: GuideSavedViewV1(json_artifact=candidate_binding(view.json_artifact),
            formatted=candidate_binding(view.formatted), display_sha256=view.display_sha256)
            for key, view in projected["views"].items()}})
    # Convert the projection refs to the archived saved-output model explicitly.
    saved = SavedGuideOutputV1.model_validate_json(canonical_bytes(saved.model_dump(mode="json")))
    newer = GuideOutputReferenceV1(saved=store("failed-candidate/saved.json", saved.model_dump(mode="json")))
    progress = GuidePageProgressV1.model_validate_json((archive / selected.progress.path).read_bytes())
    progress.saved_outputs.append(newer)
    progress.latest_stage = "writer_stopped"
    progress.stage_error = {"code": "candidate_unqualified", "message": "New candidate has no authoring producer/review"}
    progress_ref = store("failed-candidate/progress.json", progress.model_dump(mode="json"))
    manifest["guide_page_progress"][page_id] = progress_ref.path
    report = json.loads((archive / "guide-report.json").read_bytes())
    report.update(status="incomplete", complete=False)
    report["pages"][page_id].update(saved_candidate=newer.model_dump(mode="json"), output_progress=progress_ref.path)
    report_ref = store("guide-report.json", report)
    runtime = json.loads((archive / "runtime-state.json").read_bytes())
    runtime["state"] = "incomplete"
    store("runtime-state.json", runtime, manifested=False)
    manifest_ref = store("run-manifest.json", manifest, manifested=False)
    files = {**producer.files, **manifest["artifacts"], "run-manifest.json": manifest_ref.raw_sha256,
        "runtime-state.json": sha256((archive / "runtime-state.json").read_bytes()).hexdigest()}
    records = [row.model_copy(update={"files": files, "manifest_raw_sha256": manifest_ref.raw_sha256})
        if row.copied_root == producer.copied_root else row for row in records]
    selection = selected.model_copy(update={"run_manifest": manifest_ref, "report": report_ref,
        "progress": progress_ref, "newer_candidate": newer})
    row, page = _copied_page(destination, page_id, "zone", selection, records, write=True)
    assert row.source_qualification == "verified", row.issues
    assert row.generation == "complete" and row.content_review == "pass", row.issues
    assert row.source_run_status == "incomplete" and row.selected_output == selected.selected_output
    assert row.newer_candidate == newer and page.name == old_page["name"]
    assert row.selected_output.authoring is not None and row.newer_candidate.authoring is None
    return row
