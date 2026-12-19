"""Codex-only command configuration and durable shared allowance checks."""

from __future__ import annotations

import json
from dataclasses import asdict

import pytest
from typer.testing import CliRunner

from pipeline.ai.config import AISettings
from pipeline.ai.run_session import campaign_ledger
from pipeline.cli import app
from pipeline.research import commands, service, stage
from pipeline.research.results import resolve_research_result
from pipeline.research.runtime import atomic_json


def _saved_report(output, config, *, complete=True):
    guide = config.publication_format == "guide-v2"
    report = {"schema_version": "guide_preview_report.v2" if guide else "research_report.v1",
              "route": "research-guide-preview" if guide else "research-preview", "pages": {},
              "complete": complete, "status": "preview_ready" if complete else "incomplete"}
    atomic_json(output / ("guide-report.json" if guide else "research-report.json"), report)
    return report


def test_explicit_aag_trial_cli_freezes_selector_without_changing_default_configuration(tmp_path, monkeypatch):
    from pipeline.aag.contracts import AagTrialSelection

    source = tmp_path / "source"
    source.mkdir()
    atomic_json(source / "source_manifest.json", [{"entity_id": "zone-test", "entity_type": "zone",
        "name": "Test", "url": "https://example.org/Test"}])
    atomic_json(source / "source_snapshots.json", [])
    selector = AagTrialSelection(purpose_policy="aag_web_author.v12").model_dump(mode="json")
    selector_file = tmp_path / "trial.json"
    atomic_json(selector_file, selector)
    monkeypatch.setattr(commands, "_default_artifacts_runs_dir", lambda: tmp_path / "runs")
    monkeypatch.setattr("pipeline.ai.config._codex_ready", lambda _: True)
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings())
    captured = {}

    def execute(source, output, **kwargs):
        captured.update(kwargs)
        report = _saved_report(output, kwargs["config"])
        return resolve_research_result(output, report, publication_format="guide-v2")

    monkeypatch.setattr(commands, "execute_research", execute)
    result = CliRunner().invoke(app, ["research-preview", "--source-run", str(source),
        "--aag-trial-selection-file", str(selector_file)])
    assert result.exit_code == 0, result.output
    config = captured["config"]
    assert asdict(config)["aag_trial_selection"] == selector
    assert "aag_trial_selection" not in asdict(stage.ResearchConfiguration())
    assert stage.ResearchConfiguration.from_record(asdict(config)) == config
    monkeypatch.setattr(stage, "_settings", lambda _: {"backend": "fixture"})
    client, ledger = object(), type("Ledger", (), {"campaign_id": "trial"})()
    prepared = stage._preparation_inputs(source, tmp_path / "stage", client, ledger, "trial-full", config)
    assert prepared.frozen["aag_trial_selection"] == selector
    assert prepared.frozen["configuration"]["aag_trial_selection"] == selector
    assert prepared.frozen["aag_pipeline"] == "aag_web.v1"
    default = stage._preparation_inputs(source, tmp_path / "ordinary", client, ledger, "ordinary",
        stage.ResearchConfiguration(publication_format="guide-v2"))
    assert "aag_trial_selection" not in default.frozen
    with pytest.raises(ValueError, match="cannot change"):
        stage._preparation_inputs(source, tmp_path / "stage", client, ledger, "trial-full", config,
            code_profile_record=default.frozen)


@pytest.mark.parametrize("name", ["research-preview", "research-codex-preview"])
def test_help_requires_neither_key_nor_native_binary(name):
    result = CliRunner().invoke(app, [name, "--help"])
    assert result.exit_code == 0
    assert "subscription" in result.output.lower()
    assert "--run-budget-usd" not in result.output
    assert "--campaign-ceiling-usd" not in result.output


def test_disabled_provider_does_not_create_output_or_allowance(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    outputs = tmp_path / "runs"
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(outputs))
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings(enabled=False))
    result = CliRunner().invoke(
        app, ["research-preview", "--source-run", str(source), "--run-id", "research-codex-test"]
    )
    assert result.exit_code != 0 and "disabled" in result.output
    assert not outputs.exists() and not (tmp_path / "codex").exists()


@pytest.mark.parametrize(
    "variant,compare_direct", [("combined", False), ("separate", True), ("integrated", False)]
)
def test_explicit_native_override_is_qualified_and_limits_forwarded(
    tmp_path, monkeypatch, variant, compare_direct
):
    from pipeline.ai import config

    source = tmp_path / "source"
    source.mkdir()
    override = tmp_path / "native.exe"
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setattr(config, "_codex_ready", lambda path: path == override)
    monkeypatch.setattr(
        commands,
        "load_ai_settings",
        lambda: AISettings(enabled=True, codex_executable=tmp_path / "missing.exe"),
    )
    client_arguments = {}
    captured = {}

    def client(ledger, **kwargs):
        client_arguments.update(kwargs)
        return object()

    def preview(*args, **kwargs):
        captured.update(kwargs)
        kwargs["ledger"].attach_run(
            kwargs["run_id"],
            max_calls=kwargs["config"].codex_run_max_calls,
            max_tokens=kwargs["config"].codex_run_max_tokens,
        )
        return _saved_report(args[1], kwargs["config"])

    monkeypatch.setattr(service, "CodexResearchClient", client)
    monkeypatch.setattr(service, "run_research_preview", preview)
    result = CliRunner().invoke(
        app,
        [
            "research-preview",
            "--source-run",
            str(source),
            "--run-id",
            "research-codex-test",
            "--budget-id",
            "shared",
            "--codex-executable",
            str(override),
            *([] if variant == "combined" else ["--author-variant", variant]),
            *(["--compare-direct"] if compare_direct else []),
            "--max-output-tokens",
            "9876",
            "--max-input-tokens",
            "64000",
            "--publication-format",
            "guide-v2",
            "--coordinate-provider",
            "live-wowhead",
            "--live-sources",
        ],
    )
    assert result.exit_code == 0, result.output
    assert captured["config"].author_variant == variant
    assert captured["config"].compare_direct == compare_direct
    assert captured["config"].max_output_tokens == 9876
    assert captured["config"].max_input_tokens == 64000
    assert captured["config"].publication_format == "guide-v2"
    assert captured["config"].coordinate_provider == "live-wowhead"
    assert client_arguments["max_input_tokens"] == 64000
    assert captured["ledger"].summary()["accounting"] == "codex_subscription"
    assert client_arguments["executable"] == override
    assert (tmp_path / "codex/campaigns/shared.json").exists()
    assert not (tmp_path / "research-implementation/campaigns.sqlite").exists()


def test_historical_api_run_id_cannot_be_reused(tmp_path, monkeypatch):
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(tmp_path / "runs"))
    result = CliRunner().invoke(
        app, ["research-preview", "--source-run", "existing", "--run-id", "research-wpl-03"]
    )
    assert result.exit_code != 0 and "must begin research-codex-" in result.output
    assert not (tmp_path / "runs").exists()


def test_campaign_reattachment_preserves_prior_tokens_and_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(tmp_path / "runs"))
    ledger = campaign_ledger("shared")
    ledger.attach_run("earlier", max_calls=3, max_tokens=10000)
    ledger.reserve(
        "earlier", "one", "fingerprint", "writer", input_tokens=100, output_tokens=50, metadata={}
    )
    ledger.mark_dispatched("earlier", "one")
    ledger.settle("earlier", "one", input_tokens=80, output_tokens=10)
    before = ledger.summary()
    assert campaign_ledger("shared").summary() == before
    monkeypatch.setenv("LOREBOOK_CODEX_MAX_CALLS", "601")
    with pytest.raises(Exception, match="changed"):
        campaign_ledger("shared")
    saved = json.loads((tmp_path / "codex/campaigns/shared.json").read_text())
    assert saved["max_calls"] == 1200


def test_two_cli_outputs_share_the_same_lifetime_campaign_limit(tmp_path, monkeypatch):
    """A fresh output directory must not buy another generation allowance."""
    from pipeline.ai import config
    from pipeline.research.codex_runtime import CodexCampaignLedger

    source = tmp_path / "source"
    source.mkdir()
    root = tmp_path / "runs"
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(root))
    monkeypatch.setattr(config, "_codex_ready", lambda path: True)
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings(enabled=True))
    monkeypatch.setattr(service, "CodexResearchClient", lambda *args, **kwargs: object())

    def preview(*args, **kwargs):
        ledger, identifier = kwargs["ledger"], kwargs["run_id"]
        limits = kwargs["config"]
        ledger.attach_run(identifier, max_calls=limits.codex_run_max_calls,
                          max_tokens=limits.codex_run_max_tokens)
        ledger.reserve(identifier, "one", identifier, "research", input_tokens=100,
                       output_tokens=50, metadata={})
        ledger.mark_dispatched(identifier, "one")
        ledger.settle(identifier, "one", input_tokens=80, output_tokens=10)
        return _saved_report(args[1], kwargs["config"])

    monkeypatch.setattr(service, "run_research_preview", preview)
    options = ["--source-run", str(source), "--budget-id", "shared",
               "--campaign-max-calls", "1", "--campaign-max-tokens", "10000",
               "--run-max-calls", "1", "--run-max-tokens", "10000"]
    first = CliRunner().invoke(app, ["research-preview", *options, "--run-id", "research-codex-one"])
    assert first.exit_code == 0, first.output
    second = CliRunner().invoke(app, ["research-preview", *options, "--run-id", "research-codex-two"])
    assert second.exit_code != 0 and "call" in second.output.lower()
    summary = CodexCampaignLedger(tmp_path / "codex/campaigns/shared.json", "shared",
                                  max_calls=1, max_tokens=10000).summary()
    assert summary["charged_or_reserved_calls"] == 1
    assert summary["reported_or_reserved_tokens"] == 90


@pytest.mark.parametrize("revision", [0, 1, 3])
def test_resume_uses_complete_configuration_directly_at_service_boundary(tmp_path, monkeypatch, revision):
    from test_research_execution_profile import make_resume

    output, campaign_root, config = make_resume(tmp_path, monkeypatch, revision=revision)
    monkeypatch.setattr(commands, "_default_artifacts_runs_dir", lambda: output.parent)
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings(request_timeout_seconds=17))
    monkeypatch.setattr(commands, "research_preview", lambda **kwargs: pytest.fail("Resume cannot re-enter CLI"))
    captured = {}

    def execute(source, target, **kwargs):
        captured.update(source=source, target=target, **kwargs)
        report = _saved_report(target, kwargs["config"])
        return resolve_research_result(target, report, publication_format=config.publication_format)

    monkeypatch.setattr(commands, "execute_research", execute)
    result = CliRunner().invoke(app, ["research-resume", output.name])
    assert result.exit_code == 0, result.output
    assert asdict(captured["config"]) == asdict(config)
    assert captured["settings"].request_timeout_seconds == 1800
    assert captured["resume"] and captured["model"] == "saved-model"
    assert captured["campaign_root"] == campaign_root


def test_v2_route_cannot_fall_back_to_legacy_generation(tmp_path, monkeypatch):
    from pipeline.research import guide_workflow

    received = {}

    def guide(source, output, **kwargs):
        received.update(source=source, output=output, **kwargs)
        return {"route": "research-guide-preview", "complete": False}

    monkeypatch.setattr(guide_workflow, "run_guide_preview", guide)
    monkeypatch.setattr(stage, "_prepare", lambda *a, **k: pytest.fail("Legacy preparation must not run"))
    config = stage.ResearchConfiguration(publication_format="guide-v2")
    result = stage.run_research_preview(tmp_path / "source", tmp_path / "output", client=None, ledger=None,
                                       run_id="research-codex-explicit-v2", config=config)
    assert result["route"] == "research-guide-preview"
    assert received["config"] is config and received["resume"] is False
    assert not (tmp_path / "output").exists()
