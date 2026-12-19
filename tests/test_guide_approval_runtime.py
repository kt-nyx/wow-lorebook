"""Guide release boundary tests; fictional human review, never client approval.

The unit fixture substitutes ONLY catalog source qualification. Catalog tests
exercise that independent boundary; runtime, bytes, written review and archives
here use the production validators and actual Lua callbacks.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from shutil import copytree
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from typer.testing import CliRunner

from pipeline.addon import guide_catalog
from pipeline.addon import package_runtime as runtime
from pipeline.addon.approval import (
    approve_guide_bundle,
    bundle_fingerprint,
    guide_editorial_review_template,
    verify_bundle_approval,
)
from pipeline.addon.guide_catalog import AuthoringReceiptV2
from pipeline.cli import _research_status, app
from pipeline.common.io import read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
VIEWS = [f"{faction}-{mode}" for faction in ("alliance", "horde", "unknown")
         for mode in ("concealed", "revealed")]


@pytest.fixture
def unit_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    package = tmp_path / "fictional-review"
    bundle = package / "bundle"
    copytree(ROOT / "tests/fixtures/guide_v2", bundle)
    profile = runtime.guide_runtime_profile(bundle, interface=110200)
    write_json(package / "runtime-profile.json", profile)
    manifest = read_json(bundle / "manifest.json")
    expected = {key: kind for kind, names in (("zone", manifest["zone_ids"]), ("instance", manifest["instance_ids"]))
                for key in names}
    ref = {"path": "runtime-profile.json", "sha256": sha256((package / "runtime-profile.json").read_bytes()).hexdigest()}
    pages = {key: {"kind": kind, "generation": "complete", "source_qualification": "verified",
        "content_review": "pass", "link_state": "compiled", "views": {name: {
            "json_artifact": {"path": f"views/{key}-{name}.json", "sha256": "1" * 64},
            "formatted": {"path": f"views/{key}-{name}.txt", "sha256": "2" * 64},
            "display_sha256": "3" * 64} for name in VIEWS}} for key, kind in expected.items()}
    write_json(package / "authoring-receipt.json", {"schema_version": "AuthoringReceipt.v2",
        "catalog_id": "fictional-catalog", "complete": True, "expected_pages": expected,
        "required_internal_links": [{"zone_id": "zone-greenwood", "instance_id": key}
            for key in manifest["instance_ids"]], "catalog_request": ref, "artifact_map": ref,
        "pages": pages, "bundle_path": "bundle", "bundle_sha256": bundle_fingerprint(bundle),
        "runtime_sha256": profile["runtime_sha256"], "runtime_profile": ref, "runtime_interactions": ref, "issues": []})
    # Explicit upstream unit seam: this is not evidence of source qualification.
    monkeypatch.setattr(guide_catalog, "verify_guide_authoring_receipt",
        lambda path: AuthoringReceiptV2.model_validate_json(path.read_bytes()), raising=False)
    review = tmp_path / "fictional-human-review.json"
    value = guide_editorial_review_template(package / "authoring-receipt.json")
    for page in value["pages"].values():
        page["criteria"] = dict.fromkeys(page["criteria"], "pass")
        for view in page["views"].values():
            view["disposition"] = "pass"
    write_json(review, value)
    return package, bundle, review


def approve(case: tuple[Path, Path, Path]) -> Path:
    package, bundle, review = case
    return approve_guide_bundle(package, bundle, reviewer="Fictional Test Reviewer",
        reviewed_sha256=bundle_fingerprint(bundle), editorial_review=review)


def test_exact_six_view_human_review_and_distinct_preview_archives(unit_catalog: tuple[Path, Path, Path], tmp_path: Path) -> None:
    package, bundle, _ = unit_catalog
    approval = approve(unit_catalog)
    assert verify_bundle_approval(bundle, approval)["schema_version"] == "bundle_approval.v4"
    archive = tmp_path / "approved.zip"
    receipt = runtime.package_runtime(bundle, archive, interface=110200, approval=approval)
    checked = runtime.verify_guide_runtime_archive(bundle, archive, receipt_path=receipt,
        authoring_receipt=package / "authoring-receipt.json", approval=approval)
    assert checked["status"] == "approved_content" and checked["actual_client"] == "not_run"
    preview = tmp_path / "preview.zip"
    preview_receipt = runtime.package_runtime(bundle, preview, interface=110200, preview=True,
        authoring_receipt=package / "authoring-receipt.json")
    preview_data = runtime.verify_guide_runtime_archive(bundle, preview, receipt_path=preview_receipt,
        authoring_receipt=package / "authoring-receipt.json")
    assert checked["runtime_sha256"] != preview_data["runtime_sha256"]
    with ZipFile(archive) as approved_zip, ZipFile(preview) as preview_zip:
        assert approved_zip.read("Lorebook/Data.lua") != preview_zip.read("Lorebook/Data.lua")
    with pytest.raises(ValueError, match="contradictory"):
        runtime.verify_guide_runtime_archive(bundle, preview, receipt_path=preview_receipt,
            authoring_receipt=package / "authoring-receipt.json", approval=approval)
    with pytest.raises(ValueError, match="differ"):
        runtime.package_runtime(bundle, tmp_path / "wrong-interface.zip", interface=123456, approval=approval)


@pytest.mark.parametrize("change", ["criterion", "view", "view_hash", "missing_view", "missing_page", "receipt", "version"])
def test_human_review_requires_all_criteria_and_exact_views(unit_catalog: tuple[Path, Path, Path], change: str) -> None:
    package, _, review = unit_catalog
    value = read_json(review)
    page = next(iter(value["pages"].values()))
    if change == "criterion":
        page["criteria"]["timeline"] = "pending"
    elif change == "view":
        page["views"][VIEWS[0]]["disposition"] = "revise"
    elif change == "view_hash":
        page["views"][VIEWS[0]]["display_sha256"] = "4" * 64
    elif change == "missing_view":
        page["views"].pop(VIEWS[-1])
    elif change == "missing_page":
        value["pages"].pop(next(iter(value["pages"])))
    elif change == "receipt":
        value["authoring_receipt_sha256"] = "4" * 64
    else:
        value.pop("schema_version")
    write_json(review, value)
    with pytest.raises(ValueError, match="Human|human"):
        approve(unit_catalog)
    assert not (package / "bundle_approval.json").exists()


def test_incomplete_inspection_without_bundle_is_honest_status_and_never_approval(unit_catalog: tuple[Path, Path, Path]) -> None:
    package, _, review = unit_catalog
    receipt = package / "authoring-receipt.json"
    value = read_json(receipt)
    value.update(complete=False, issues=["Saved prose remains unapproved"])
    for key in ("bundle_path", "bundle_sha256", "runtime_sha256", "runtime_profile", "runtime_interactions"):
        value[key] = None
    write_json(receipt, value)
    pending = guide_editorial_review_template(receipt)
    assert all(verdict == "pending" for page in pending["pages"].values() for verdict in page["criteria"].values())
    status = _research_status(package)
    assert status["bundle"] is None and status["complete"] is False
    assert status["human_approval"] is False and status["publication"] == "pending"
    result = CliRunner().invoke(app, ["research-approve", "--review-dir", str(package), "--reviewer", "Fictional",
        "--reviewed-sha256", "0" * 64, "--editorial-review", str(review)])
    assert result.exit_code != 0 and "no runtime bundle" in result.output


def test_archive_tamper_and_runtime_or_content_change_reject(unit_catalog: tuple[Path, Path, Path], tmp_path: Path) -> None:
    package, bundle, _ = unit_catalog
    approval = approve(unit_catalog)
    archive = tmp_path / "approved.zip"
    receipt = runtime.package_runtime(bundle, archive, interface=110200, approval=approval)
    with ZipFile(archive, "a") as target:
        target.writestr("Lorebook/unexpected.lua", "changed", compress_type=ZIP_DEFLATED)
    # Even a substituted outer archive checksum cannot authorize a new member.
    value = read_json(receipt)
    value["archive_sha256"] = sha256(archive.read_bytes()).hexdigest()
    write_json(receipt, value)
    with pytest.raises(ValueError, match="members"):
        runtime.verify_guide_runtime_archive(bundle, archive, receipt_path=receipt,
            authoring_receipt=package / "authoring-receipt.json", approval=approval)
    page = bundle / "zones/zone-greenwood.json"
    page.write_bytes(page.read_bytes() + b" ")
    with pytest.raises(ValueError, match="bytes changed"):
        verify_bundle_approval(bundle, approval)


def test_profile_binds_effective_toc_interface_assets_and_actual_callbacks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = tmp_path / "bundle"
    copytree(ROOT / "tests/fixtures/guide_v2", bundle)
    profile = runtime.guide_runtime_profile(bundle, interface=110200)
    assert {"Lorebook.toc", "Data.lua", "Core.lua", "GuideV2.lua"} <= profile["files"].keys()
    assert profile["runtime_sha256"] != runtime.guide_runtime_profile(bundle, interface=123456)["runtime_sha256"]
    evidence = runtime.guide_runtime_interaction_evidence(bundle, interface=110200)
    assert evidence["actual_client"] == "not_run" and len(evidence["view_contexts"]) == 6
    assert all(count > 0 for count in evidence["checks"].values())
    assert evidence["driver_sha256"] == sha256(Path(runtime.__file__).read_bytes()).hexdigest()
    original_toc = runtime._effective_toc
    monkeypatch.setattr(runtime, "_effective_toc", lambda *args, **kwargs: original_toc(*args, **kwargs) + b"\n## Notes: changed\n")
    assert profile["runtime_sha256"] != runtime.guide_runtime_profile(bundle, interface=110200)["runtime_sha256"]
    monkeypatch.setattr(runtime, "_effective_toc", original_toc)
    original_files = runtime._runtime_files
    def changed_renderer(value: dict) -> dict[str, bytes]:
        files = original_files(value)
        files["GuideV2.lua"] += b"\n-- changed renderer\n"
        return files
    monkeypatch.setattr(runtime, "_runtime_files", changed_renderer)
    assert profile["runtime_sha256"] != runtime.guide_runtime_profile(bundle, interface=110200)["runtime_sha256"]
    monkeypatch.setattr(runtime, "_runtime_files", original_files)
    asset = bundle / "textures/safe-portrait.tga"
    asset.write_bytes(asset.read_bytes() + b"changed")
    with pytest.raises(ValueError):
        runtime.guide_runtime_profile(bundle, interface=110200)


@pytest.mark.parametrize("arguments", [[], ["--source-run", "a", "--catalog-request", "b"]])
def test_review_cli_requires_one_explicit_input(tmp_path: Path, arguments: list[str]) -> None:
    result = CliRunner().invoke(app, ["research-review", "--review-dir", str(tmp_path / "review"), *arguments])
    assert result.exit_code != 0 and "exactly one" in result.output


def test_guide_review_cli_never_uses_legacy_map(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["research-review", "--review-dir", str(tmp_path / "review"),
        "--catalog-request", str(tmp_path / "request.json"), "--artifact-map", "legacy.json"])
    assert result.exit_code != 0 and "legacy review route" in result.output


def test_review_cli_dispatches_guide_source_to_catalog_and_reports_nullable_bundle(
    unit_catalog: tuple[Path, Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from pipeline.addon import authoring_receipt

    package, _, _ = unit_catalog
    source = tmp_path / "source"
    source.mkdir()
    write_json(source / "run-manifest.json", {"frozen": {"configuration": {"publication_format": "guide-v2"}}})
    selected: list[Path] = []
    monkeypatch.setattr(guide_catalog, "guide_catalog_request_from_run", lambda path: selected.append(path) or object())
    monkeypatch.setattr(guide_catalog, "prepare_guide_catalog", lambda request, out: package / "authoring-receipt.json", raising=False)
    def forbidden_legacy(*args: object, **kwargs: object) -> None:
        pytest.fail("Guide-v2 CLI was sent through the legacy generic builder")
    monkeypatch.setattr(authoring_receipt, "prepare_research_review", forbidden_legacy)
    result = CliRunner().invoke(app, ["research-review", "--source-run", str(source), "--review-dir", str(package)])
    assert result.exit_code == 0, result.output
    assert selected == [source]
    payload = json.loads(result.output)
    assert payload["route"] == "research-guide-v2" and payload["operation"] == "guide_catalog"
    assert payload["bundle"] == str(package / "bundle") and payload["human_approval"] is False
    receipt = package / "authoring-receipt.json"
    value = read_json(receipt)
    value.update(complete=False, issues=["Missing current source qualification"])
    for key in ("bundle_path", "bundle_sha256", "runtime_sha256", "runtime_profile", "runtime_interactions"):
        value[key] = None
    write_json(receipt, value)
    # A new review destination has a different honest pending template.
    (package / "editorial-review.pending.json").unlink()
    result = CliRunner().invoke(app, ["research-review", "--catalog-request", str(tmp_path / "request.json"),
        "--review-dir", str(package)])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["bundle"] is None and payload["complete"] is False
