"""Interrupted real saves stay inspectable without acquiring manuscript/review rights.

These tests use real immutable saves, progress, hashes and the v3 result readers.
There is no model/native authentication seam: no producer or model is involved.
"""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.addon.guide_v2 import validate_guide
from pipeline.research.guide_authoring import PreparedDraft
from pipeline.research.guide_authoring_artifacts import current_progress, record_stage_failure
from pipeline.research.guide_workflow import save_guide_views
from pipeline.research.results import read_research_result, resolve_research_result
from pipeline.research.runtime import atomic_json, digest
from pipeline.research.stage import _Run


def output_run(tmp_path):
    frozen = {"run_id": "research-codex-output-recovery", "code_profile": "research_active_code.v2",
              "configuration": {"publication_format": "guide-v2"}}
    run = SimpleNamespace(directory=tmp_path, manifest={"schema_version": "research_run.v1",
        "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": {}})
    run.save = lambda path, value: _Run.save(run, path, value)
    return run


def prepared_page():
    path = Path(__file__).parent / "fixtures/guide_v2/instances/instance-emerald-archive.json"
    page = validate_guide(json.loads(path.read_text(encoding="utf-8")))
    return PreparedDraft(mode="complete_guide", page=page, plan_sha256="a" * 64,
        selection_sha256="b" * 64, draft_sha256="c" * 64,
        page_sha256=digest(page.model_dump(mode="json")), structurally_complete=False,
        status="incomplete", gaps=["Synthetic source gap"], field_sources={})


def cold_result(run, page_id, row):
    report = {"schema_version": "guide_preview_report.v3", "route": "research-guide-preview",
        "operation": "guide_generation", "catalog_state": "not_assembled",
        "run_id": run.manifest["frozen"]["run_id"], "frozen_digest": run.manifest["frozen_digest"],
        "complete": False, "status": "incomplete", "human_approval": False, "pages": {page_id: row}}
    atomic_json(run.directory / "guide-report.json", report)
    resolved = resolve_research_result(run.directory, report, publication_format="guide-v2")
    cold = read_research_result(run.directory)
    assert cold.pages == resolved.pages
    assert cold.complete is False and cold.bundle_path is None
    return cold.pages[page_id]


@pytest.mark.parametrize("boundary,expected_files", [("first_view", 1), ("prepared", 13)])
def test_interrupted_view_save_keeps_exact_partial_hashes_through_real_cold_reader(tmp_path, boundary, expected_files):
    run, prepared = output_run(tmp_path), prepared_page()
    page_id = prepared.page.instance_id
    save = run.save

    def fail_later(path, value):
        if (boundary == "first_view" and "/views/" in path) or (
                boundary == "prepared" and path.endswith("/prepared-draft.json")):
            raise OSError("Synthetic IO stop after actual manuscript bytes exist")
        save(path, value)

    run.save = fail_later
    with pytest.raises(OSError, match="Synthetic IO stop") as error:
        save_guide_views(run, prepared, revision=0, unlinked=True)
    progress = current_progress(run, page_id)
    assert len(progress.partial_artifacts) == expected_files
    assert not progress.saved_outputs and progress.selected_output is None and progress.completed_review is None
    row = record_stage_failure(run, page_id, "saving_manuscript", error.value)
    selected = cold_result(run, page_id, row)
    assert selected["status"] == "incomplete" and selected["complete"] is False
    assert selected["manuscript_available"] is False and selected["saved_candidate_available"] is False
    assert not {"page", "prepared_draft", "saved_candidate", "selected_output", "review"} & selected.keys()
    assert len(selected["partial_artifacts"]) == expected_files
    for binding in selected["partial_artifacts"]:
        assert binding["path"].startswith(f"guides/{page_id}/revision-0/unlinked/")
        raw = (run.directory / binding["path"]).read_bytes()
        assert sha256(raw).hexdigest() == binding["raw_sha256"] == run.manifest["artifacts"][binding["path"]]
    assert any(binding["path"].endswith("/page.json") for binding in selected["partial_artifacts"])


def test_prewriter_failure_cold_reader_keeps_empty_progress_without_manuscript_or_review(tmp_path):
    run, page_id = output_run(tmp_path), "zone-not-written"
    row = record_stage_failure(run, page_id, "writer", ValueError("Synthetic writer validation stop"))
    selected = cold_result(run, page_id, row)
    assert selected["status"] == "incomplete" and selected["complete"] is False
    assert selected["error_type"] == "ValueError" and selected["failing_stage"] == "writer"
    assert selected["manuscript_available"] is False and selected["saved_candidate_available"] is False
    assert not {"page", "prepared_draft", "partial_artifacts", "saved_candidate", "selected_output", "review"} & selected.keys()
    progress = current_progress(run, page_id)
    assert not progress.saved_outputs and not progress.partial_artifacts
    assert progress.selected_output is None and progress.completed_review is None
