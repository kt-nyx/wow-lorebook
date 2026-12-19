"""Offline review imports bind saved authors, independent reviews and sources."""

from __future__ import annotations

import json
import shutil
from hashlib import file_digest
from pathlib import Path
from typing import Any, cast

import pytest
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_authoring import CombinedProvider
from test_research_authoring import run as run_combined
from test_research_authoring import setup as setup_combined
from test_research_stage import _Provider, _run

from pipeline.addon.authoring_receipt import (
    ArtifactRef,
    prepare_research_review,
    propose_research_artifact_map,
    verify_authoring_receipt,
    verify_research_artifact_map,
)
from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.runtime import atomic_json, digest
from pipeline.research.wiki import WikiClient


def _sha(path: Path) -> str:
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def complete_archive(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from pipeline.research import stage

    # This module-scoped fixture precedes function-scoped archival seams. Build
    # its historical receipt with the scripted transport, never a live producer.
    with pytest.MonkeyPatch.context() as archived:
        archived.setattr(stage, "reject_legacy_aag_generation", lambda: None)
        report, directory, _, _ = _run(tmp_path_factory.mktemp("receipt-source"), _Provider())
    assert report["complete"]
    _legacy_report(directory)
    return directory


def _legacy_report(root: Path) -> None:
    report = _json(root / "research-report.json")
    for page in report["pages"].values():
        page.pop("final_artifacts", None)
    atomic_json(root / "research-report.json", report)


def _copy(source: Path, root: Path) -> Path:
    destination = root / "archive"
    shutil.copytree(source, destination)
    return destination


def _rehash(root: Path, relative: str) -> None:
    path = root / "run-manifest.json"
    manifest = _json(path)
    manifest["artifacts"][relative] = _sha(root / relative)
    atomic_json(path, manifest)


def test_complete_import_is_exact_and_uses_no_generator_or_network(
    complete_archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = {
        p.relative_to(complete_archive): _sha(p) for p in complete_archive.rglob("*") if p.is_file()
    }
    monkeypatch.setattr(
        CodexResearchClient,
        "perform_model_turn",
        lambda *a, **k: pytest.fail("Offline import must not generate"),
    )
    monkeypatch.setattr(
        WikiClient, "_request", lambda *a, **k: pytest.fail("Offline import must not fetch")
    )
    path = prepare_research_review(complete_archive, tmp_path / "review")
    receipt = verify_authoring_receipt(path)
    assert receipt.complete and not receipt.issues
    assert receipt.expected_pages == {"zone-grove": "zone", "instance-school": "instance"}
    assert {
        p.relative_to(complete_archive): _sha(p) for p in complete_archive.rglob("*") if p.is_file()
    } == original
    assert {
        p.relative_to(path.parent / "retained-run"): _sha(p)
        for p in (path.parent / "retained-run").rglob("*")
        if p.is_file()
    } == original
    assert all(
        (path.parent / reference.path).read_text(encoding="utf-8").startswith("# ")
        for reference in receipt.formatted_pages.values()
    )


def test_combined_parent_children_and_repaired_brief_choose_the_actual_writer(
    tmp_path: Path,
) -> None:
    for name, provider in (
        ("combined", CombinedProvider()),
        ("repaired", CombinedProvider(needs_brief_repair=True)),
        ("rewritten", CombinedProvider(unsafe=True)),
        ("source-corrected", CombinedProvider(source_correction=True)),
    ):
        root = tmp_path / name
        root.mkdir()
        inputs = setup_combined(root, provider)
        report = run_combined(inputs)
        assert report["complete"]
        recorded = propose_research_artifact_map(inputs[1])
        assert all(
            refs.model_dump(mode="json", exclude_none=True)
            == report["pages"][page_id]["final_artifacts"]
            for page_id, refs in recorded.pages.items()
        )
        assert verify_research_artifact_map(inputs[1], recorded).complete
        before = inputs[3].summary()
        assert run_combined(inputs, resume=True) == report
        assert inputs[3].summary() == before
        _legacy_report(inputs[1])
        mapping = propose_research_artifact_map(inputs[1])
        assert verify_research_artifact_map(inputs[1], mapping).complete
        for refs in mapping.pages.values():
            assert refs.draft is not None
            assert (refs.authoring_parent is None) is (name in {"repaired", "source-corrected"})
            if name != "combined":
                assert "authored-draft" not in refs.draft.path
        path = prepare_research_review(inputs[1], root / "review", artifact_map=mapping)
        assert verify_authoring_receipt(path).complete
        if name == "repaired":
            brief_ref = mapping.pages["zone-grove"].brief
            assert brief_ref is not None
            brief = _json(inputs[1] / brief_ref.path)
            brief["payload"]["frame_relation"] = "conflicting"
            atomic_json(inputs[1] / brief_ref.path, brief)
            _rehash(inputs[1], brief_ref.path)
            report = _json(inputs[1] / "research-report.json")
            report["pages"]["zone-grove"]["brief_receipt"]["artifact_sha256"] = _sha(
                inputs[1] / brief_ref.path
            )
            atomic_json(inputs[1] / "research-report.json", report)
            pages = dict(mapping.pages)
            pages["zone-grove"] = pages["zone-grove"].model_copy(
                update={
                    "brief": ArtifactRef(
                        path=brief_ref.path, sha256=_sha(inputs[1] / brief_ref.path)
                    )
                }
            )
            changed = mapping.model_copy(
                update={
                    "pages": pages,
                    "run_manifest": ArtifactRef(
                        path="run-manifest.json", sha256=_sha(inputs[1] / "run-manifest.json")
                    ),
                    "research_report": ArtifactRef(
                        path="research-report.json", sha256=_sha(inputs[1] / "research-report.json")
                    ),
                }
            )
            with pytest.raises(ValueError, match="not reconciled"):
                verify_research_artifact_map(inputs[1], changed)


def test_new_explicit_final_paths_avoid_ambiguity_and_reject_bad_links(tmp_path: Path) -> None:
    report, root, _, _ = _run(tmp_path, _Provider())
    assert report["complete"]
    mapping = propose_research_artifact_map(root)
    draft = mapping.pages["zone-grove"].draft
    assert draft is not None
    duplicate = "editorial/zone-grove/draft-999.json"
    shutil.copyfile(root / draft.path, root / duplicate)
    _rehash(root, duplicate)
    assert propose_research_artifact_map(root).pages["zone-grove"].draft == draft
    assert verify_research_artifact_map(root, propose_research_artifact_map(root)).complete
    report = _json(root / "research-report.json")
    report["pages"]["zone-grove"]["final_artifacts"]["review"] = report["pages"]["instance-school"][
        "final_artifacts"
    ]["review"]
    atomic_json(root / "research-report.json", report)
    with pytest.raises(ValueError, match="main authoring artifact"):
        verify_research_artifact_map(root, propose_research_artifact_map(root))


def test_duplicate_content_candidates_need_explicit_map_not_largest_suffix(
    complete_archive: Path, tmp_path: Path
) -> None:
    root = _copy(complete_archive, tmp_path)
    original = propose_research_artifact_map(root)
    draft = original.pages["zone-grove"].draft
    assert draft is not None
    duplicate = "editorial/zone-grove/draft-999.json"
    shutil.copyfile(root / draft.path, root / duplicate)
    _rehash(root, duplicate)
    with pytest.raises(ValueError, match="Explicit artifact map needed"):
        propose_research_artifact_map(root)
    explicit = original.model_copy(
        update={
            "run_manifest": ArtifactRef(
                path="run-manifest.json", sha256=_sha(root / "run-manifest.json")
            )
        }
    )
    assert verify_research_artifact_map(root, explicit).complete


def test_empty_boundary_dependencies_cannot_be_blessed_by_rehashing_manifest(
    complete_archive: Path, tmp_path: Path
) -> None:
    root = _copy(complete_archive, tmp_path)
    mapping = propose_research_artifact_map(root)
    reference = mapping.pages["zone-grove"].boundary_basis
    assert reference is not None
    data = _json(root / reference.path)
    data["dependencies"] = []
    atomic_json(root / reference.path, data)
    _rehash(root, reference.path)
    refreshed = propose_research_artifact_map(root)
    with pytest.raises(ValueError, match="dependency inventory is incomplete"):
        verify_research_artifact_map(root, refreshed)


def test_current_reader_display_headers_do_not_replace_retained_dependency_headers(
    complete_archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = cast(Any, CaptureLibrary.documents).fget
    assert original is not None

    def current_headers(reader: CaptureLibrary) -> dict[str, Any]:
        result = cast(dict[str, Any], original(reader))
        for header in result.values():
            header["name"] = "A changed current reader display label"
        return result

    monkeypatch.setattr(CaptureLibrary, "documents", property(current_headers))
    path = prepare_research_review(complete_archive, tmp_path / "review")
    assert verify_authoring_receipt(path).complete


def test_mutated_state_cannot_reassign_main_role_authority(
    complete_archive: Path, tmp_path: Path
) -> None:
    root = _copy(complete_archive, tmp_path)
    state = _json(root / "runtime-state.json")
    state["configuration_hash"] = "0" * 64
    atomic_json(root / "runtime-state.json", state)
    with pytest.raises(ValueError, match="consistent explicit research"):
        propose_research_artifact_map(root)


def test_public_instance_navigation_cannot_disappear_from_a_complete_catalog(
    complete_archive: Path,
    tmp_path: Path,
) -> None:
    root = _copy(complete_archive, tmp_path)
    mapping = propose_research_artifact_map(root)
    refs = mapping.pages["zone-grove"]
    assert refs.page is not None and refs.projection is not None
    page = _json(root / refs.page.path)
    assert page["instance_links"]
    page["instance_links"] = []
    atomic_json(root / refs.page.path, page)
    projection = _json(root / refs.projection.path)
    projection["page"] = page
    atomic_json(root / refs.projection.path, projection)
    report = _json(root / "research-report.json")
    report["pages"]["zone-grove"]["public_page_digest"] = digest(page)
    atomic_json(root / "research-report.json", report)
    _rehash(root, refs.page.path)
    _rehash(root, refs.projection.path)
    with pytest.raises(ValueError, match="Public instance links"):
        verify_research_artifact_map(root, propose_research_artifact_map(root))


def test_wrong_subject_review_and_parent_byte_changes_reject(
    complete_archive: Path, tmp_path: Path
) -> None:
    mapping = propose_research_artifact_map(complete_archive)
    pages = dict(mapping.pages)
    pages["zone-grove"] = pages["zone-grove"].model_copy(
        update={"review": pages["instance-school"].review}
    )
    with pytest.raises(ValueError, match="main authoring artifact"):
        verify_research_artifact_map(complete_archive, mapping.model_copy(update={"pages": pages}))
    (tmp_path / "combined").mkdir()
    inputs = setup_combined(tmp_path / "combined", CombinedProvider())
    assert run_combined(inputs)["complete"]
    path = prepare_research_review(inputs[1], tmp_path / "review")
    receipt = verify_authoring_receipt(path)
    retained = path.parent / receipt.archive_path
    parent = propose_research_artifact_map(retained).pages["zone-grove"].authoring_parent
    assert parent is not None
    with (retained / parent.path).open("ab") as target:
        target.write(b" ")
    with pytest.raises(ValueError, match="changed"):
        verify_authoring_receipt(path)


def test_incomplete_preview_is_explicit_and_paths_cannot_escape(tmp_path: Path) -> None:
    (tmp_path / "incomplete").mkdir()
    report, directory, _, _ = _run(tmp_path / "incomplete", _Provider(blocked_boundary=True))
    assert not report["complete"]
    path = prepare_research_review(directory, tmp_path / "review")
    receipt = verify_authoring_receipt(path)
    assert not receipt.complete and receipt.issues
    for value in ("../outside.json", "/absolute.json", "C:/outside.json", "a\\b.json"):
        with pytest.raises(ValueError, match="relative POSIX"):
            ArtifactRef(path=value, sha256="0" * 64)
