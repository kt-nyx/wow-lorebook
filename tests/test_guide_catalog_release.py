"""Complete fictional source closure reaches the actual offline release boundary.

All model decisions and the explicitly written human review are fictional test
inputs. The only substituted execution component is the external subprocess;
production source/native/cold/catalog/approval/archive validators remain active.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from shutil import copytree

import pytest
from guide_catalog_fixture import complete_pair
from test_guide_catalog import selected_old_cold_variant

from pipeline.addon.approval import (
    approve_guide_bundle,
    bundle_fingerprint,
    guide_editorial_review_template,
)
from pipeline.addon.guide_catalog import (
    AuthoringReceiptV2,
    guide_catalog_request_from_run,
    prepare_guide_catalog,
    verify_guide_authoring_receipt,
)
from pipeline.addon.package_runtime import package_runtime, verify_guide_runtime_archive
from pipeline.common.io import read_json, write_json
from pipeline.research.stage import _code_fingerprints


def files(root: Path) -> dict[str, str]:
    return {path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def test_actual_normal_pair_retained_source_catalog_human_approval_and_export_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    code = _code_fingerprints()
    generation = tmp_path / "generation"
    f = complete_pair(generation, monkeypatch)
    assert f.report["complete"] is True
    assert all(row["source_disposition"] == "pass" and row["reader_dispositions"] == ["pass"] * 6
               for row in f.report["pages"].values())
    assert "submit_story_decisions" in f.runner.calls and "submit_roster_floor" in f.runner.calls
    before = files(generation)
    request = guide_catalog_request_from_run(f.directory)
    original = tmp_path / "review-original"
    receipt_path = prepare_guide_catalog(request, original)
    assert files(generation) == before
    receipt = AuthoringReceiptV2.model_validate_json(receipt_path.read_bytes())
    assert receipt.complete and receipt.bundle_path == "bundle" and not receipt.issues
    assert receipt.human_approval == "pending" and receipt.actual_client == "not_run"
    assert all(len(row.views) == 6 for row in receipt.pages.values())

    # Copy the whole review package, then remove every original fixture root
    # from its recorded location before source qualification and approval.
    moved = tmp_path / "review-moved"
    copytree(original, moved)
    generation.rename(tmp_path / "originals-unavailable")
    original.rename(tmp_path / "original-review-unavailable")
    receipt_path = moved / "authoring-receipt.json"
    assert verify_guide_authoring_receipt(receipt_path) == receipt
    selected_old_cold_variant(moved, tmp_path / "selected-old-newer-unreviewed")
    template = guide_editorial_review_template(receipt_path)
    assert all(value == "pending" for row in template["pages"].values() for value in row["criteria"].values())
    for page in template["pages"].values():
        page["criteria"] = dict.fromkeys(page["criteria"], "pass")
        for view in page["views"].values():
            view["disposition"] = "pass"
    review = tmp_path / "fictional-test-only-human-review.json"
    write_json(review, template)
    bundle = moved / receipt.bundle_path
    approval = approve_guide_bundle(moved, bundle, reviewer="Fictional Test-Only Reviewer",
        reviewed_sha256=bundle_fingerprint(bundle), editorial_review=review)
    assert read_json(approval)["schema_version"] == "bundle_approval.v4"
    archive = tmp_path / "fictional-approved.zip"
    archive_receipt = package_runtime(bundle, archive, interface=request.interface, approval=approval)
    checked = verify_guide_runtime_archive(bundle, archive, receipt_path=archive_receipt,
        authoring_receipt=receipt_path, approval=approval)
    assert checked["status"] == "approved_content" and checked["actual_client"] == "not_run"
    assert _code_fingerprints() == code
