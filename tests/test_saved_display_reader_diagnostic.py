"""Saved reader diagnostics preserve clean displays and ordinary reader checks."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from pipeline.research.guide_review import (
    DIMENSIONS,
    GuideReaderReview,
    _reader_fields,
    _visible_links,
    guide_review_views,
)
from pipeline.research.runtime import digest
from tests.test_guide_authoring import plain_page
from tests.test_guide_review import reader_answer

PATH = Path(__file__).parents[1] / "artifacts/guide-implementation/stage5/full-guide-inputs/run_saved_display_reader_diagnostic_v1.py"
SPEC = importlib.util.spec_from_file_location("saved_display_reader_test", PATH)
assert SPEC is not None and SPEC.loader is not None
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


def saved_case(tmp_path):
    page = plain_page()
    view = guide_review_views(page)[0]
    page_id = page.zone_id
    packet = {"subject": {"id": page_id}, "review_scope": "complete_guide", "scope_note": "Ordinary full display",
        "dimensions": list(DIMENSIONS), "view": {"key": view.key, "context": view.context.model_dump(mode="json"),
        "visible_fields": _reader_fields(view.display), "visible_links": _visible_links(view.display), "markdown": view.markdown}}
    phase_path = f"editorial/{page_id}/guide-review-1-reader-0.json"
    stem = f"guides/{page_id}/revision-1"
    phase = {"header": {"input_hashes": {"packet": digest({"packet": packet, "prior_history": None,
        "authorized_registry_corrections": None})}}, "history": [{"role": "user", "content": json.dumps(packet)},
        {"role": "assistant", "content": "OLD_PRIVATE_REVIEW_DO_NOT_COPY"}],
        "payload": {"notes": ["OLD_PRIVATE_REVIEW_DO_NOT_COPY"]}}
    files = {phase_path: phase, stem + "/page.json": page.model_dump(mode="json"),
        stem + "/views/alliance-concealed.json": view.display, stem + "/views/alliance-concealed.md": view.markdown}
    for relative, value in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
    manifest = {"frozen_digest": "synthetic-origin", "artifacts": {r: RUNNER.file_hash(tmp_path / r) for r in files}}
    (tmp_path / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return page_id, packet, phase_path


def test_clean_first_packet_excludes_old_judgments_and_ignores_unrelated_append(tmp_path):
    page, packet, _ = saved_case(tmp_path)
    manifest = json.loads((tmp_path / "run-manifest.json").read_text(encoding="utf-8"))
    manifest["artifacts"]["unrelated-later-phase.json"] = "new-unrelated-entry"
    (tmp_path / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    case = RUNNER.case_from_saved(tmp_path, page, 1)
    assert case["packet"] == packet
    assert "OLD_PRIVATE_REVIEW_DO_NOT_COPY" not in json.dumps(case)
    assert "payload" not in case and "history" not in case


def test_rehashed_packet_cannot_change_the_actual_saved_default_display(tmp_path):
    page, packet, relative = saved_case(tmp_path)
    path = tmp_path / relative
    phase = json.loads(path.read_text(encoding="utf-8"))
    packet["view"]["markdown"] += "\nA made-up warning."
    phase["history"][0]["content"] = json.dumps(packet)
    phase["header"]["input_hashes"]["packet"] = digest({"packet": packet, "prior_history": None,
        "authorized_registry_corrections": None})
    path.write_text(json.dumps(phase), encoding="utf-8")
    manifest = json.loads((tmp_path / "run-manifest.json").read_text(encoding="utf-8"))
    manifest["artifacts"][relative] = RUNNER.file_hash(path)
    (tmp_path / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="exact original draft"):
        RUNNER.case_from_saved(tmp_path, page, 1)


@pytest.mark.parametrize("fault", ["concealed-target", "source-proof", "missing-dimension"])
def test_saved_reader_retains_visible_target_and_normal_dimension_source_guards(tmp_path, fault):
    _page, packet, _ = saved_case(tmp_path)
    value = reader_answer()
    if fault == "missing-dimension":
        value["dimensions"].pop()
    else:
        value["findings"] = [{"key": "reader-note", "code": "wording", "severity": "minor",
            "targets": [{"kind": "projected_text", "key": packet["view"]["visible_fields"][0]["key"], "field_or_null": None}],
            "evidence_ids": [], "explanation": "A minor wording issue", "requested_action": "rewrite", "next_question_or_null": None}]
        if fault == "concealed-target":
            value["findings"][0]["targets"][0]["key"] = "/unoffered-private-field"
        else:
            value["findings"][0]["evidence_ids"] = ["ev-never-delivered"]
    with pytest.raises(ValueError, match="unoffered|source-free|each declared"):
        RUNNER.validate_saved_reader(GuideReaderReview.model_validate(value), packet)


def test_saved_reader_keeps_minor_notes_without_claiming_material_failure(tmp_path):
    _page, packet, _ = saved_case(tmp_path)
    RUNNER.validate_saved_reader(GuideReaderReview.model_validate(reader_answer()), packet)
    config = RUNNER.configuration()
    assert (config.codex_run_max_calls, config.codex_run_max_tokens, config.deadline_seconds) == (40, 12_000_000, 1800)
    assert not config.live_sources and config.coordinate_provider == "none" and config.review_turns == 4
