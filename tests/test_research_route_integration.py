"""Thin opt-in entry points preserve research checks and skip legacy authoring."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from shutil import copytree
from typing import Any

import pytest
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_stage import _Provider, _run
from typer.testing import CliRunner

from pipeline import cli
from pipeline.common.io import read_json, write_json
from pipeline.orchestrator import flow, stages
from pipeline.research import service
from pipeline.research.results import resolve_research_result
from pipeline.research.runtime import ResearchRuntimeError
from scripts import run_captured_pipeline as captured


@pytest.mark.parametrize("complete", [True, False])
def test_research_flow_uses_shared_service_before_context_or_any_legacy_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, complete: bool,
) -> None:
    root, source = tmp_path / "runs", tmp_path / "source"
    source.mkdir()
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(root))
    monkeypatch.setenv("LOREBOOK_CODEX_CAMPAIGN_ID", "shared-campaign")
    settings = object()
    monkeypatch.setattr(stages, "load_ai_settings", lambda: settings)
    calls: list[dict[str, Any]] = []

    def execute(source_run: Path, output: Path, **kwargs: Any) -> dict[str, Any]:
        assert source_run == source and not output.exists()
        assert kwargs["settings"] is settings
        assert kwargs["campaign_root"] == root.parent / "codex/campaigns"
        assert kwargs["campaign_id"] == "shared-campaign"
        assert kwargs["config"].max_output_tokens == 10000
        assert kwargs["config"].publication_format == "guide-v2"
        assert kwargs["config"].deadline_seconds == 5400
        assert not kwargs["config"].live_sources
        calls.append(kwargs)
        (output / "bundle").mkdir(parents=True)
        report = {"schema_version": "research_report.v1", "route": "research-preview", "pages": {}, "complete": complete}
        write_json(output / "research-report.json", report)
        return resolve_research_result(output, report, publication_format="legacy-v1")

    monkeypatch.setattr(service, "execute_research", execute)
    monkeypatch.setattr(flow, "create_run_context", lambda *a, **k: pytest.fail("Research cannot pre-create context"))
    monkeypatch.setattr(flow, "_run_stage_with_retry", lambda *a, **k: pytest.fail("Research cannot enter legacy stages/retries"))
    result = flow.run_pipeline_flow.fn(run_id="research-codex-test", research_source=source, retries_per_stage=7)
    assert len(calls) == 1 and result["validate"]["passed"] is complete
    assert result["validate"]["release_certified"] is False
    assert (root / "research-codex-test/traces/manifests/research.json").is_file()


def test_research_failure_is_not_retried_and_conflicts_do_not_initialize_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, source = tmp_path / "runs", tmp_path / "source"
    source.mkdir()
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(root))
    monkeypatch.setattr(stages, "load_ai_settings", lambda: object())
    calls = []

    def fail(*a: Any, **k: Any) -> Any:
        calls.append(1)
        raise ResearchRuntimeError("Explicitly blocked native execution")

    monkeypatch.setattr(service, "execute_research", fail)
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        flow.run_pipeline_flow.fn(research_source=source, outline_preview=True)
    with pytest.raises(ResearchRuntimeError, match="blocked"):
        flow.run_pipeline_flow.fn(run_id="research-codex-test", research_source=source, retries_per_stage=9)
    assert len(calls) == 1 and not root.exists()
    monkeypatch.setattr(cli, "run_pipeline_flow", lambda **k: pytest.fail("Conflicting modes cannot dispatch"))
    conflict = CliRunner().invoke(cli.app, ["run", "--research-source", str(source), "--outline"])
    assert conflict.exit_code != 0 and "not both" in conflict.output
    misuse = CliRunner().invoke(cli.app, ["run", "--research-live-sources"])
    assert misuse.exit_code != 0 and "requires research-source" in misuse.output


def test_guide_route_announces_actual_report_without_bundle(tmp_path, monkeypatch):
    from pipeline.research.stage import ResearchConfiguration

    root = tmp_path / "runs"
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(root))
    monkeypatch.setattr(stages, "load_ai_settings", lambda: object())

    def execute(source, output, **kwargs):
        output.mkdir(parents=True)
        report = {"schema_version": "guide_preview_report.v2", "route": "research-guide-preview",
                  "complete": False, "status": "incomplete", "pages": {"missing": {"complete": False}}}
        write_json(output / "guide-report.json", report)
        return resolve_research_result(output, report, publication_format="guide-v2")

    monkeypatch.setattr(service, "execute_research", execute)
    result = stages.run_research_stage(tmp_path / "source", run_id="research-codex-guide",
        config=ResearchConfiguration(publication_format="guide-v2"))
    assert result["route"] == "research-guide-preview" and result["addon_bundle_path"] is None
    assert result["validate"]["validation_report_path"] == str(root / "research-codex-guide/guide-report.json")
    manifest = read_json(root / "research-codex-guide/traces/manifests/research.json")
    assert "guide-report.json" in json.dumps(manifest)
    assert "research-report.json" not in json.dumps(manifest)
    assert not (root / "research-codex-guide/bundle").exists()


def test_cli_live_research_is_explicit_and_forwards_the_existing_native_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed = {}

    def run(**kwargs: Any) -> dict[str, Any]:
        observed.update(kwargs)
        return {"run_id": "research-codex-test", "validate": {"passed": True, "release_certified": False}}

    monkeypatch.setattr(cli, "run_pipeline_flow", run)
    result = CliRunner().invoke(cli.app, ["run", "--research-source", str(tmp_path), "--research-live-sources"])
    assert result.exit_code == 0, result.output
    assert observed["research_config"].live_sources
    assert observed["research_config"].publication_format == "guide-v2"
    assert observed["research_config"].deadline_seconds == 5400
    assert observed["research_config"].max_output_tokens == 10000


def test_reserved_research_run_without_any_markers_never_initializes_legacy_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "runs"
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(root))
    for name in ("ensure_run_context", "run_addon_bundle_stage", "run_validate_stage"):
        monkeypatch.setattr(cli, name, lambda *a, **k: pytest.fail("Reserved research ID cannot fall through"))
    runner = CliRunner()
    for command in ("addon-bundle", "validate"):
        missing = runner.invoke(cli.app, [command, "--run-id", "research-codex-missing"])
        assert missing.exit_code != 0 and not root.exists()
    existing = root / "research-codex-markers-deleted"
    existing.mkdir(parents=True)
    for command in ("addon-bundle", "validate"):
        result = runner.invoke(cli.app, [command, "--run-id", existing.name])
        assert result.exit_code != 0 and list(existing.iterdir()) == []


def test_review_commands_inspect_exact_research_data_without_legacy_fallback_or_automatic_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, source_run, _, _ = _run(tmp_path, _Provider())
    assert report["complete"]
    before = {p.relative_to(source_run): p.read_bytes() for p in source_run.rglob("*") if p.is_file()}
    review = tmp_path / "review-package"
    runner = CliRunner()
    prepared = runner.invoke(cli.app, ["research-review", "--source-run", str(source_run), "--review-dir", str(review)])
    assert prepared.exit_code == 0, prepared.output
    pending = read_json(review / "editorial-review.pending.json")
    assert all(value == "pending" for checks in pending["pages"].values() for value in checks.values())
    for name in ("ensure_run_context", "run_addon_bundle_stage", "run_validate_stage", "record_stage_reexecution"):
        monkeypatch.setattr(cli, name, lambda *a, **k: pytest.fail("Research must not fall back to legacy handlers"))
    for command in ("addon-bundle", "validate"):
        result = runner.invoke(cli.app, [command, "--run-id", str(review)])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["release_certified"] is False
    gated = runner.invoke(cli.app, ["validate", "--run-id", str(review), "--release-gate"])
    assert gated.exit_code == 1
    refused = runner.invoke(cli.app, ["research-approve", "--review-dir", str(review), "--reviewer", "Fictional Reviewer",
                                     "--reviewed-sha256", pending["bundle_sha256"],
                                     "--editorial-review", str(review / "editorial-review.pending.json")])
    assert refused.exit_code != 0 and not (review / "bundle_approval.json").exists()
    assert before == {p.relative_to(source_run): p.read_bytes() for p in source_run.rglob("*") if p.is_file()}
    # A missing report still leaves an explicit research run marker. It must not
    # become an ordinary permissive validation/bundle operation.
    orphan = tmp_path / "orphaned-run"
    copytree(source_run, orphan)
    (orphan / "research-report.json").unlink()
    missing = runner.invoke(cli.app, ["validate", "--run-id", str(orphan)])
    assert missing.exit_code != 0
    write_json(orphan / "run-manifest.json", {"schema_version": "unknown-version"})
    unknown = runner.invoke(cli.app, ["addon-bundle", "--run-id", str(orphan)])
    assert unknown.exit_code != 0
    (review / "authoring-receipt.json").write_text("{broken", encoding="utf-8")
    corrupt = runner.invoke(cli.app, ["addon-bundle", "--run-id", str(review)])
    assert corrupt.exit_code != 0


def test_explicit_fictional_human_review_reaches_research_cli_release_verification(tmp_path: Path) -> None:
    _, source_run, _, _ = _run(tmp_path, _Provider())
    review = tmp_path / "review-package"
    runner = CliRunner()
    assert runner.invoke(cli.app, ["research-review", "--source-run", str(source_run), "--review-dir", str(review)]).exit_code == 0
    human = read_json(review / "editorial-review.pending.json")
    for checks in human["pages"].values():
        checks.update(dict.fromkeys(checks, "pass"))
    checked = tmp_path / "fictional-human-review.json"
    write_json(checked, human)
    result = runner.invoke(cli.app, ["research-approve", "--review-dir", str(review), "--reviewer", "Fictional CLI Reviewer",
                                    "--reviewed-sha256", human["bundle_sha256"], "--editorial-review", str(checked)])
    assert result.exit_code == 0, result.output
    released = runner.invoke(cli.app, ["validate", "--run-id", str(review), "--release-gate"])
    assert released.exit_code == 0 and json.loads(released.output)["release_certified"] is True


def test_captured_research_route_branches_before_legacy_manifest_context_or_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "source"
    seen = {}

    def execute(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"run_id": kwargs["run_id"], "addon_bundle_path": "new/bundle",
                "route": "research-preview",
                "validate": {"passed": True, "release_certified": False,
                             "validation_report_path": "new/research-report.json"}}

    monkeypatch.setattr(captured, "run_pipeline_flow", execute)
    for name in ("ensure_run_context", "capture_requests", "load_ai_settings"):
        monkeypatch.setattr(captured, name, lambda *a, **k: pytest.fail("Legacy initialization cannot run"))
    monkeypatch.setattr(captured.subprocess, "check_output", lambda *a, **k: pytest.fail("No legacy revision lookup"))
    monkeypatch.setattr(sys, "argv", ["runner", "--run-id", "research-codex-script", "--research-source", str(source)])
    captured.main()
    assert seen["research_source"] == source and seen["retries_per_stage"] == 0
    assert not seen["research_config"].live_sources and seen["research_config"].deadline_seconds == 5400
    assert seen["research_config"].publication_format == "guide-v2"
    assert json.loads(capsys.readouterr().out)["release_certified"] is False
    monkeypatch.setattr(sys, "argv", ["runner", "--run-id", "research-codex-script", "--research-source", str(source),
                                      "--research-live-sources"])
    captured.main()
    assert seen["research_config"].live_sources
    monkeypatch.setattr(sys, "argv", ["runner", "--run-id", "research-codex-script", "--research-live-sources"])
    with pytest.raises(SystemExit) as misuse:
        captured.main()
    assert misuse.value.code == 2
    for extra in (["--model-limit", "0"], ["--outline"], ["--manifest", "legacy.json"]):
        monkeypatch.setattr(sys, "argv", ["runner", "--run-id", "research-codex-script", "--research-source", str(source), *extra])
        with pytest.raises(SystemExit) as refused:
            captured.main()
        assert refused.value.code == 2


@pytest.mark.parametrize("complete", [True, False])
def test_captured_guide_format_reports_actual_route_and_nullable_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], complete: bool,
) -> None:
    """Opting into guides must not claim a legacy bundle or hide a failed check."""
    source = tmp_path / "source"
    seen = {}

    def execute(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"run_id": kwargs["run_id"], "route": "research-guide-preview",
                "addon_bundle_path": None,
                "validate": {"passed": complete, "release_certified": False,
                             "validation_report_path": "new/guide-report.json"}}

    monkeypatch.setattr(captured, "run_pipeline_flow", execute)
    monkeypatch.setattr(captured, "ensure_run_context", lambda *a, **k: pytest.fail("No legacy initialization"))
    monkeypatch.setattr(sys, "argv", ["runner", "--run-id", "research-codex-script", "--research-source", str(source),
                                      "--publication-format", "guide-v2"])
    if complete:
        captured.main()
    else:
        with pytest.raises(SystemExit) as stopped:
            captured.main()
        assert stopped.value.code == 1
    assert seen["research_config"].publication_format == "guide-v2"
    assert seen["retries_per_stage"] == 0 and seen["release_gate"] is False
    output = json.loads(capsys.readouterr().out)
    assert output == {"run_id": "research-codex-script", "route": "research-guide-preview",
                      "complete": complete, "release_certified": False, "bundle": None,
                      "report": "new/guide-report.json"}


def test_captured_publication_format_requires_research_before_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(captured, "run_pipeline_flow", lambda **k: pytest.fail("Invalid route cannot dispatch"))
    monkeypatch.setattr(sys, "argv", ["runner", "--run-id", "research-codex-script", "--publication-format", "guide-v2"])
    with pytest.raises(SystemExit) as stopped:
        captured.main()
    assert stopped.value.code == 2
