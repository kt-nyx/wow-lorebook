"""AAG-only routing and inspect-only keep native work explicit."""

import json

from typer.testing import CliRunner

from pipeline.aag.contracts import AagTask
from pipeline.cli import app


def _subject(tmp_path):
    task = AagTask.model_validate({"subject": {"id": "zone-test-coast", "name": "Test Coast", "kind": "zone"},
        "depiction": {"id": "retail", "label": "The persistent Retail zone"}})
    path = tmp_path / "task.json"
    path.write_text(task.model_dump_json(), encoding="utf-8")
    return task, path


def test_inspect_only_shows_real_clean_author_request_without_client_or_ledger(tmp_path, monkeypatch):
    from pipeline.aag import commands

    task, path = _subject(tmp_path)
    monkeypatch.setattr(commands, "_existing_ledger", lambda *_: (_ for _ in ()).throw(AssertionError("ledger touched")))
    result = CliRunner().invoke(app, ["research-section", "--section", "at-a-glance", "--subject-file", str(path), "--inspect-only"])
    assert result.exit_code == 0, result.output
    value = json.loads(result.output)
    assert value["author_request"]["payload"] == {"task": task.model_dump(mode="json")}
    assert value["safety_context"]["status"] == "minimal"
    assert value["model_dispatched"] is False


def test_retired_brief_is_rejected_before_native_setup(tmp_path):
    result = CliRunner().invoke(app, ["research-section", "--section", "at-a-glance", "--from-brief", str(tmp_path / "absent.json")])
    assert result.exit_code != 0
    assert "retired" in result.output


def test_non_aag_section_cannot_enter_aag_native_route(tmp_path):
    _, path = _subject(tmp_path)
    result = CliRunner().invoke(app, ["research-section", "--section", "history", "--subject-file", str(path)])
    assert result.exit_code != 0
    assert "Only --section at-a-glance" in result.output


def test_fresh_task_rejects_inherited_research_fields(tmp_path):
    task, path = _subject(tmp_path)
    data = task.model_dump(mode="json")
    data["approved_notes"] = ["old story brief"]
    path.write_text(json.dumps(data), encoding="utf-8")
    result = CliRunner().invoke(app, ["research-section", "--section", "at-a-glance", "--subject-file", str(path), "--inspect-only"])
    assert result.exit_code != 0
    assert "Extra inputs" in result.output


def test_live_execution_needs_explicit_existing_campaign(tmp_path, monkeypatch):
    _, path = _subject(tmp_path)
    monkeypatch.delenv("LOREBOOK_CODEX_CAMPAIGN_ID", raising=False)
    result = CliRunner().invoke(app, ["research-section", "--section", "at-a-glance", "--subject-file", str(path)])
    assert result.exit_code != 0
    assert "existing --budget-id" in result.output
