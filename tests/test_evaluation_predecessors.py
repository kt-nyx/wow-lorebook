"""Registered predecessor membership and exact immutable import lineage."""

from __future__ import annotations

import json

import pytest
from test_evaluation_importers import _load, _write
from test_evaluation_importers import archive as archive
from test_evaluation_reporting import make_result
from typer.testing import CliRunner

from pipeline.evaluation.commands import app
from pipeline.evaluation.importers import ImportProblem, import_archives
from pipeline.evaluation.models import record_digest
from pipeline.evaluation.store import CaseStore


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_current_a_b_c_bind_registered_ids_without_copying_grades(archive, tmp_path):
    first, store, originals = _load(archive, tmp_path / "a")
    store.put_result(make_result(originals[0]))
    before = snapshot(store.root)
    second, _, successors = _load(archive, tmp_path / "b", predecessor_root=store.root)
    assert _load(archive, tmp_path / "b", predecessor_root=store.root)[0] == second
    third, _, descendants = _load(archive, tmp_path / "c", predecessor_root=tmp_path / "b")
    for parent, child in (*zip(originals, successors), *zip(successors, descendants)):
        assert ":import-" in parent.case_id
        assert child.provenance["predecessor_case"] == {
            "case_id": parent.case_id, "case_sha256": parent.digest, "binding_status": "verified"}
    selected = successors[0].provenance["import_specification"]["predecessor_collection"]
    assert selected == {"collection_id": first.collection_id, "collection_sha256": record_digest(first)}
    assert first.case_ids != second.case_ids != third.case_ids
    assert snapshot(store.root) == before
    assert not (tmp_path / "b/results").exists() and not (tmp_path / "c/results").exists()
    assert not (tmp_path / "b/annotations").exists()


def test_selected_collection_ignores_unregistered_and_unrelated_cases(archive, tmp_path):
    collection, store, cases = _load(archive, tmp_path / "prior")
    alternate = cases[0].model_copy(update={"case_id": "same-page-unselected"})
    store.put_case(alternate)
    selected = collection.model_copy(update={"collection_id": "selected"})
    store.put_collection(selected)
    store.put_collection(collection.model_copy(update={"collection_id": "other",
        "case_ids": (alternate.case_id, cases[1].case_id)}))
    before = snapshot(store.root)
    _, _, successors = _load(archive, tmp_path / "out", predecessor_root=store.root,
        predecessor_collection_id="selected")
    assert successors[0].provenance["predecessor_case"]["case_id"] == cases[0].case_id
    assert snapshot(store.root) == before


def test_archive_subset_keeps_predecessors_original_registry(archive, tmp_path):
    other = tmp_path / "other-archive"
    _write(other, "guide-report.json", {"schema_version": "unknown", "pages": {"zone-other": {}}})
    collection = import_archives([archive, other], tmp_path / "prior")
    store = CaseStore(tmp_path / "prior", archives=collection.archives)
    before = snapshot(store.root)
    _, _, successors = _load(archive, tmp_path / "out", predecessor_root=store.root)
    assert len(successors) == 2
    assert [case.provenance["predecessor_case"]["case_id"] for case in successors] == list(collection.case_ids[:2])
    assert snapshot(store.root) == before


@pytest.mark.parametrize("fault", ["missing", "ambiguous", "missing_detail", "wrong_archive"])
def test_missing_ambiguous_or_inconsistent_selected_membership_rejects(archive, tmp_path, fault):
    collection, store, cases = _load(archive, tmp_path / "prior")
    selected = collection.model_copy(update={"collection_id": "selected"})
    if fault == "missing":
        selected = selected.model_copy(update={"case_ids": (cases[1].case_id,)})
    elif fault == "ambiguous":
        duplicate = cases[0].model_copy(update={"case_id": "duplicate-registered-page"})
        store.put_case(duplicate)
        selected = selected.model_copy(update={"case_ids": (*collection.case_ids, duplicate.case_id)})
    elif fault == "missing_detail":
        selected = selected.model_copy(update={"case_ids": (*collection.case_ids, "missing-detail")})
    else:
        selected = selected.model_copy(update={"archives": tuple(root.model_copy(update={
            "path": str(tmp_path / "different-archive")}) for root in collection.archives)})
    # Write through a store with the selected record's own registry; no archive file is changed.
    CaseStore(store.root, archives=selected.archives).put_collection(selected)
    before = snapshot(store.root)
    with pytest.raises((ImportProblem, FileNotFoundError)):
        _load(archive, tmp_path / "out", predecessor_root=store.root,
            predecessor_collection_id="selected")
    assert snapshot(store.root) == before


def test_missing_collection_does_not_fall_back_to_bare_case_files(archive, tmp_path):
    from pipeline.evaluation.importers import _case_id

    collection, _, cases = _load(archive, tmp_path / "a")
    bare = CaseStore(tmp_path / "bare", archives=collection.archives)
    for case in cases:
        bare.put_case(case.model_copy(update={"case_id": _case_id(case.archive_id, case.page_id)}))
    with pytest.raises(FileNotFoundError):
        _load(archive, tmp_path / "out", predecessor_root=bare.root)


@pytest.mark.parametrize("nested", [True, False])
def test_successor_cannot_modify_an_overlapping_predecessor_store(archive, tmp_path, nested):
    _, prior, _ = _load(archive, tmp_path / "prior")
    before = snapshot(prior.root)
    output = prior.root / "successor" if nested else prior.root
    with pytest.raises(ValueError, match="must not overlap"):
        _load(archive, output, predecessor_root=prior.root)
    assert snapshot(prior.root) == before


@pytest.mark.parametrize("pages", [None, {"": {}, " ": {}, "zone-missing": {}}])
def test_whole_archive_and_exact_invalid_page_error_identities_survive(tmp_path, pages):
    source = tmp_path / "source"
    source.mkdir()
    if pages is None:
        (source / "guide-report.json").write_text("{broken", encoding="utf-8")
    else:
        _write(source, "guide-report.json", {"schema_version": "guide_preview_report.v2",
            "route": "research-guide-preview", "pages": pages})
    _, prior, cases = _load(source, tmp_path / "a")
    _, _, successors = _load(source, tmp_path / "b", predecessor_root=prior.root)
    assert len(cases) == (1 if pages is None else 3)
    assert [case.provenance["predecessor_case"]["case_id"] for case in successors] == [case.case_id for case in cases]


def test_changed_evidence_has_new_case_but_retains_exact_predecessor(archive, tmp_path):
    _, prior, cases = _load(archive, tmp_path / "a")
    before = snapshot(prior.root)
    report_path = archive / "guide-report.json"
    report = json.loads(report_path.read_bytes())
    report["pages"]["zone-missing"]["status"] = "stopped"
    _write(archive, "guide-report.json", report)
    _, _, successors = _load(archive, tmp_path / "b", predecessor_root=prior.root)
    assert all(child.case_id != parent.case_id for parent, child in zip(cases, successors))
    assert successors[1].provenance["predecessor_case"]["case_sha256"] == cases[1].digest
    assert snapshot(prior.root) == before


def test_cli_selects_explicit_predecessor_collection(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _write(source, "guide-report.json", {"schema_version": "unknown", "pages": {"zone-a": {}}})
    selected = import_archives([source], tmp_path / "prior", collection_id="custom")
    response = CliRunner().invoke(app, ["import", "--archive", str(source),
        "--collection-dir", str(tmp_path / "out"), "--predecessor-collection", str(tmp_path / "prior"),
        "--predecessor-collection-id", "custom"])
    assert response.exit_code == 0, response.output
    successor = CaseStore(tmp_path / "out").get_collection("saved-guides")
    case = CaseStore(tmp_path / "out").get_case(successor.case_ids[0])
    assert case.provenance["predecessor_case"]["case_id"] == selected.case_ids[0]
