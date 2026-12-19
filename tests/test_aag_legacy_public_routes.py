"""Current public generation cannot silently select an archival AAG producer."""

from dataclasses import asdict
from inspect import signature
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from pipeline.ai.config import AISettings
from pipeline.cli import app
from pipeline.research import commands, service, stage
from pipeline.research.runtime import ResearchRuntimeError


@pytest.mark.parametrize("command", ["research-preview", "research-codex-preview"])
def test_public_research_default_reaches_guide_v2(tmp_path, monkeypatch, command):
    from test_research_commands import _saved_report

    from pipeline.research.results import resolve_research_result

    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings(enabled=True))
    monkeypatch.setattr(AISettings, "provider_ready", property(lambda self: True))
    seen = []

    def execute(_source, output, **kwargs):
        config = kwargs["config"]
        seen.append(config.publication_format)
        report = _saved_report(output, config)
        return resolve_research_result(output, report, publication_format=config.publication_format)

    monkeypatch.setattr(commands, "execute_research", execute)
    result = CliRunner().invoke(app, [command, "--source-run", str(source)])
    assert result.exit_code == 0, result.output
    assert seen == ["guide-v2"]
    assert signature(service.execute_research).parameters["config"].default.publication_format == "guide-v2"


@pytest.mark.parametrize("command", ["research-preview", "research-codex-preview"])
def test_explicit_legacy_cli_refuses_before_settings_or_native_calls(tmp_path, monkeypatch, command):
    monkeypatch.setattr(commands, "load_ai_settings", lambda: pytest.fail("Read live settings"))
    monkeypatch.setattr(commands, "execute_research", lambda *a, **k: pytest.fail("Reached execution"))
    result = CliRunner().invoke(app, [command, "--source-run", str(tmp_path / "absent"),
                                    "--publication-format", "legacy-v1"])
    assert result.exit_code != 0
    assert "generation is retired" in result.output and "guide-v2" in result.output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("resume", [False, True])
def test_legacy_service_and_stage_refuse_before_preparation(tmp_path, monkeypatch, resume):
    monkeypatch.setattr(service, "load_research_resume", lambda *a: pytest.fail("Loaded live resume"))
    monkeypatch.setattr(service, "CodexCampaignLedger", lambda *a, **k: pytest.fail("Opened allowance"))
    monkeypatch.setattr(stage, "_prepare", lambda *a, **k: pytest.fail("Prepared legacy model run"))
    config = stage.ResearchConfiguration(publication_format="legacy-v1")
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        service.execute_research(tmp_path / "missing", tmp_path / "output", run_id="research-codex-old",
                                 settings=AISettings(enabled=False), campaign_id="none", campaign_root=tmp_path,
                                 config=config, resume=resume)
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        stage.run_research_preview(tmp_path / "missing", tmp_path / "output", client=None, ledger=None,
                                   run_id="research-codex-old", config=config, resume=resume)
    assert not list(tmp_path.iterdir())


def test_direct_research_default_is_guide_v2(tmp_path, monkeypatch):
    from pipeline.research import guide_workflow

    seen = []
    monkeypatch.setattr(guide_workflow, "run_guide_preview", lambda *a, **k: seen.append(k["config"]) or {})
    stage.run_research_preview(tmp_path / "source", tmp_path / "output", client=None, ledger=None, run_id="new")
    assert seen[0].publication_format == "guide-v2"


@pytest.mark.parametrize("arguments", [["outline-preview", "--source-run", "absent"], ["run", "--outline"]])
def test_retired_outline_cli_refuses_before_creating_run(tmp_path, monkeypatch, arguments):
    import pipeline.cli as cli

    monkeypatch.setattr(cli, "ensure_run_context", lambda *a, **k: pytest.fail("Read a source run"))
    monkeypatch.setattr(cli, "create_run_context", lambda *a, **k: pytest.fail("Created a run"))
    monkeypatch.setattr(cli, "run_pipeline_flow", lambda *a, **k: pytest.fail("Dispatched an old flow"))
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code != 0
    assert "generation is retired" in result.output and "guide-v2" in result.output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("arguments", [["--outline"], ["--research-source", "absent", "--publication-format", "legacy-v1"]])
def test_captured_runner_retires_legacy_routes_before_setup(monkeypatch, capsys, arguments):
    import sys

    from scripts import run_captured_pipeline as captured

    monkeypatch.setattr(captured, "ensure_run_context", lambda *a, **k: pytest.fail("Created a run"))
    monkeypatch.setattr(captured, "run_pipeline_flow", lambda *a, **k: pytest.fail("Dispatched a flow"))
    monkeypatch.setattr(sys, "argv", ["runner", "--run-id", "retired", *arguments])
    with pytest.raises(SystemExit) as failure:
        captured.main()
    assert failure.value.code == 2
    assert "generation is retired" in capsys.readouterr().err


def test_retired_outline_flow_and_direct_stage_refuse_before_any_work(tmp_path, monkeypatch):
    import pipeline.orchestrator.flow as flow
    from pipeline.generate import outline_stage

    monkeypatch.setattr(flow, "create_run_context", lambda *a, **k: pytest.fail("Created a run"))
    monkeypatch.setattr(outline_stage, "load_ai_settings", lambda: pytest.fail("Bound native settings"))
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        flow.run_pipeline_flow.fn(outline_preview=True)
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        outline_stage.run_outline_stage(SimpleNamespace())
    assert not list(tmp_path.iterdir())


def test_historical_configuration_still_decodes_without_becoming_live():
    archived = stage.ResearchConfiguration(publication_format="legacy-v1")
    assert stage.ResearchConfiguration.from_record(asdict(archived)) == archived
    assert stage.ResearchConfiguration().publication_format == "legacy-v1"
