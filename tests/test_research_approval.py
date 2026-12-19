"""Human approval binds a fictional research guide to its retained originals."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from shutil import copytree
from typing import Any

import pytest
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_stage import _client, _Provider, _run, _sources

from pipeline.addon import package_runtime as runtime_module
from pipeline.addon.approval import (
    approve_research_bundle,
    bundle_files,
    bundle_fingerprint,
    verify_bundle_approval,
    verify_research_bundle_approval,
)
from pipeline.addon.package_runtime import package_runtime, runtime_review_fingerprint
from pipeline.common.io import read_json, write_json
from pipeline.research import stage

_CHECKS = ("story_coverage", "grounding", "timeline", "spoiler_safety", "in_world_voice", "readability")


@pytest.fixture
def approval_case(tmp_path: Path) -> tuple[Path, Path, Path]:
    from pipeline.addon.authoring_receipt import prepare_research_review, verify_authoring_receipt

    report, source_run, _, _ = _run(tmp_path, _Provider())
    assert report["complete"]
    package = tmp_path / "review-package"
    receipt_path = prepare_research_review(source_run, package)
    receipt = verify_authoring_receipt(receipt_path)
    bundle = package / receipt.bundle_path
    review = tmp_path / "fictional-human-review.json"
    write_json(review, {
        "bundle_sha256": bundle_fingerprint(bundle), "runtime_sha256": runtime_review_fingerprint(bundle),
        "authoring_receipt_sha256": sha256(receipt_path.read_bytes()).hexdigest(),
        "pages": {page: dict.fromkeys(_CHECKS, "pass") for page in receipt.expected_pages},
    })
    return package, bundle, review


def _approve(case: tuple[Path, Path, Path]) -> Path:
    package, bundle, review = case
    return approve_research_bundle(package, bundle, reviewer="Fictional Human Reviewer",
                                   reviewed_sha256=bundle_fingerprint(bundle), editorial_review=review)


def test_research_approval_packages_via_existing_dispatch_and_relocates_without_original_generator(
    tmp_path: Path, approval_case: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    package, bundle, _ = approval_case
    approval = _approve(approval_case)
    assert read_json(approval)["schema_version"] == "bundle_approval.v3"
    assert read_json(approval)["route"] == "research-preview"
    retained = tmp_path / "relocated-review"
    copytree(package, retained)
    for name in ("source", "preview"):
        original, unavailable = tmp_path / name, tmp_path / (name + "-unavailable")
        assert original.resolve().is_relative_to(tmp_path.resolve())
        assert unavailable.resolve().is_relative_to(tmp_path.resolve())
        original.rename(unavailable)
    # The approval is about retained generation evidence, not today's generator.
    monkeypatch.setattr(stage, "_code_fingerprints", lambda: {"different-generator.py": "new-version"})
    checked = verify_bundle_approval(retained / "bundle", retained / approval.name)
    assert checked == verify_research_bundle_approval(bundle, approval)
    archive = tmp_path / "fictional-approved.zip"
    packaged = read_json(package_runtime(retained / "bundle", archive, interface=123456,
                                        approval=retained / approval.name))
    assert packaged["status"] == "approved_content"
    assert packaged["content_sha256"] == checked["content_sha256"]


def test_every_human_check_and_expected_page_is_required_before_approval(
    approval_case: tuple[Path, Path, Path],
) -> None:
    package, _, review = approval_case
    original = read_json(review)
    for page in original["pages"]:
        for check in _CHECKS:
            changed = read_json(review)
            changed["pages"][page][check] = "fail"
            write_json(review, changed)
            with pytest.raises(ValueError, match="every expected page"):
                _approve(approval_case)
            assert not (package / "bundle_approval.json").exists()
            write_json(review, original)
    missing = read_json(review)
    missing["pages"].pop(next(iter(missing["pages"])))
    write_json(review, missing)
    with pytest.raises(ValueError, match="every expected page"):
        _approve(approval_case)
    write_json(review, original)
    original["authoring_receipt_sha256"] = "wrong-generation"
    write_json(review, original)
    with pytest.raises(ValueError, match="exact sources"):
        _approve(approval_case)


def test_human_pass_claims_cannot_release_an_honest_incomplete_research_preview(tmp_path: Path) -> None:
    from pipeline.addon.authoring_receipt import prepare_research_review, verify_authoring_receipt

    report, source_run, _, _ = _run(tmp_path, _Provider(blocked_boundary=True))
    assert not report["complete"]
    package = tmp_path / "incomplete-review"
    receipt_path = prepare_research_review(source_run, package)
    receipt = verify_authoring_receipt(receipt_path)
    assert not receipt.complete and receipt.issues
    bundle = package / receipt.bundle_path
    review = tmp_path / "unfounded-human-passes.json"
    write_json(review, {
        "bundle_sha256": receipt.bundle_sha256, "runtime_sha256": receipt.runtime_sha256,
        "authoring_receipt_sha256": sha256(receipt_path.read_bytes()).hexdigest(),
        "pages": {page: dict.fromkeys(_CHECKS, "pass") for page in receipt.expected_pages},
    })
    with pytest.raises(ValueError, match="Incomplete research"):
        _approve((package, bundle, review))
    assert not (package / "bundle_approval.json").exists()


@pytest.mark.parametrize("catalog", ["instance_only", "unreachable_instance"])
def test_narratively_complete_but_unusable_runtime_catalog_cannot_be_release_approved(
    tmp_path: Path, catalog: str,
) -> None:
    from pipeline.addon.authoring_receipt import prepare_research_review, verify_authoring_receipt

    class NoInstanceCard(_Provider):
        def _response(self, terminal: str, args: dict[str, Any]) -> Any:
            if terminal == "submit_draft":
                args["units"] = [unit for unit in args["units"] if unit["slot"] != "instance_link"]
            return super()._response(terminal, args)

    source = _sources(tmp_path / "source")
    rows = read_json(source / "source_manifest.json")
    if catalog == "instance_only":
        rows = [row for row in rows if row["entity_type"] == "instance"]
    else:
        for row in rows:
            row.pop("parent_zone_id", None)
    write_json(source / "source_manifest.json", rows)
    client, ledger = _client(tmp_path, NoInstanceCard())
    source_run = tmp_path / "preview"
    report = stage.run_research_preview(source, source_run, client=client, ledger=ledger, run_id="pair",
                                        config=stage.ResearchConfiguration(author_variant="separate"))
    assert report["complete"], report["pages"]
    package = tmp_path / "review-package"
    receipt_path = prepare_research_review(source_run, package)
    receipt = verify_authoring_receipt(receipt_path)
    assert receipt.complete  # Useful previews can have a narrower requested scope.
    review = tmp_path / "human-review.json"
    write_json(review, {})
    with pytest.raises(ValueError, match="at least one zone|cannot be opened"):
        _approve((package, package / receipt.bundle_path, review))
    assert not (package / "bundle_approval.json").exists()


def test_retained_source_projection_catalog_and_review_bytes_remain_release_dependencies(
    approval_case: tuple[Path, Path, Path],
) -> None:
    package, bundle, _ = approval_case
    approval = _approve(approval_case)
    archive = package / "retained-run"
    paths = [
        next((archive / "sources/objects/raw").glob("*/*.bin")),
        archive / "source_manifest.json",
        archive / "editorial/zone-grove/projection-0.json",
        archive / "editorial/zone-grove/boundary-basis.json",
        bundle / "zones/zone-grove.json", bundle / "nav/index.json",
        package / "authoring-receipt.json", package / "editorial-review.json",
    ]
    for path in paths:
        original = path.read_bytes()
        try:
            path.write_bytes(original + b" ")
            with pytest.raises(ValueError):
                verify_bundle_approval(bundle, approval)
        finally:
            path.write_bytes(original)
    verify_bundle_approval(bundle, approval)


def test_current_renderer_change_invalidates_research_approval(
    approval_case: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, bundle, _ = approval_case
    approval = _approve(approval_case)
    original = runtime_module._runtime_files

    def changed(runtime: dict[str, Any]) -> dict[str, bytes]:
        return {**original(runtime), "Core.lua": b"-- Changed fictional renderer"}

    monkeypatch.setattr(runtime_module, "_runtime_files", changed)
    with pytest.raises(ValueError, match="[Rr]enderer|display|runtime"):
        verify_bundle_approval(bundle, approval)


def test_legacy_approval_cannot_certify_a_research_bundle_even_with_matching_hashes(
    tmp_path: Path, approval_case: tuple[Path, Path, Path],
) -> None:
    _, bundle, _ = approval_case
    legacy = tmp_path / "forged-legacy-v2.json"
    write_json(legacy, {
        "schema_version": "bundle_approval.v2", "files": bundle_files(bundle),
        "content_sha256": bundle_fingerprint(bundle), "runtime_sha256": runtime_review_fingerprint(bundle),
        "reviewer": "Fictional Reviewer", "reviewed_at": "2026-01-01T00:00:00Z",
    })
    with pytest.raises(ValueError, match="Legacy.*research"):
        verify_bundle_approval(bundle, legacy)


def test_unknown_routes_contradictory_catalog_and_escaping_receipts_fail_closed(
    approval_case: tuple[Path, Path, Path],
) -> None:
    _, bundle, _ = approval_case
    approval = _approve(approval_case)
    original = read_json(approval)
    variants = [
        {**original, "route": "outline-preview"},
        {**original, "schema_version": "bundle_approval.v4"},
        {**original, "expected_pages": {"zone-other": "zone"}},
        {**original, "required_internal_links": []},
        {**original, "authoring_receipt": {**original["authoring_receipt"], "path": "../authoring-receipt.json"}},
    ]
    for changed in variants:
        write_json(approval, changed)
        with pytest.raises(ValueError):
            verify_bundle_approval(bundle, approval)
    write_json(approval, original)
    manifest = bundle / "manifest.json"
    data = read_json(manifest)
    write_json(manifest, {**data, "route": "unrecognized-author"})
    with pytest.raises(ValueError, match="route"):
        verify_bundle_approval(bundle, approval)
