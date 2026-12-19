"""Exact normal resume and route reading use saved facts without native setup."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, replace
from hashlib import sha256

import pytest
from typer.testing import CliRunner

from pipeline import cli
from pipeline.ai.config import AISettings
from pipeline.research import commands, prompts, service, stage
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.results import read_research_result, resolve_research_result
from pipeline.research.runtime import ResearchRuntimeError, atomic_json, digest


def make_resume(tmp_path, monkeypatch, *, revision=3, config=None):
    output = tmp_path / "runs/research-codex-resume-test"
    source = tmp_path / "source"
    source.mkdir()
    rows = [{"entity_id": "zone-fixture", "entity_type": "zone", "name": "Fixture", "url": "https://warcraft.wiki.gg/wiki/Fixture"}]
    atomic_json(source / "source_manifest.json", rows)
    atomic_json(source / "source_snapshots.json", [])
    config = config or stage.ResearchConfiguration(author_variant="separate", live_sources=True, source_max_attempts=7,
        max_input_tokens=64000, publication_format="guide-v2", coordinate_provider="live-wowhead",
        guide_revision_limit=revision)
    frozen = {"run_id": output.name, "source_run": str(source), "campaign_id": "shared",
        "source_manifest_sha256": sha256((source / "source_manifest.json").read_bytes()).hexdigest(),
        "source_snapshots_sha256": sha256((source / "source_snapshots.json").read_bytes()).hexdigest(),
        "source_snapshots_name": "source_snapshots.json", "configuration": asdict(config),
        "code_profile": stage.CURRENT_CODE_PROFILE,
        "code": stage._code_fingerprints(), "prompts": prompts.prompt_fingerprints(),
        "client": {"backend": "codex_subscription", "model": "saved-model", "reasoning_effort": "medium",
            "execution": {"executable": str(tmp_path / "native.exe"), "request_policy": {
                "schema_version": "native_request_policy.v1", "request_timeout_seconds": 1800,
                "deadline_policy": "clamp_to_original_absolute_deadline"}}}}
    from pipeline.common.page_catalog import build_page_catalog

    atomic_json(output / "source_manifest.json", rows)
    atomic_json(output / "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {"source_manifest.json": frozen["source_manifest_sha256"]}})
    atomic_json(output / "runtime-state.json", {"schema_version": "research_runtime.v1",
        "configuration_hash": digest(frozen), "deadline_seconds": config.deadline_seconds,
        "deadline": time.time() + 900, "limits": stage._run_limits(build_page_catalog(rows), config), "counters": {"writer": 1},
        "counted_operations": {"writer": ["prior"]}, "state": "researching"})
    campaign_root = tmp_path / "codex/campaigns"
    ledger = CodexCampaignLedger(campaign_root / "shared.json", "shared", max_calls=100, max_tokens=5000000)
    ledger.attach_run(output.name, max_calls=config.codex_run_max_calls, max_tokens=config.codex_run_max_tokens)
    return output, campaign_root, config


def edit_frozen(output, change):
    path = output / "run-manifest.json"
    manifest = json.loads(path.read_text())
    change(manifest["frozen"])
    manifest["frozen_digest"] = digest(manifest["frozen"])
    atomic_json(path, manifest)
    state = json.loads((output / "runtime-state.json").read_text())
    state["configuration_hash"] = manifest["frozen_digest"]
    atomic_json(output / "runtime-state.json", state)


@pytest.mark.parametrize("mutate", [lambda c: c.pop("guide_revision_limit"),
    lambda c: c.update(unknown=True), lambda c: c.update(guide_revision_limit="3"),
    lambda c: c.update(guide_revision_limit=4), lambda c: c.update(live_sources=1)])
def test_configuration_requires_complete_typed_fields(mutate):
    record = asdict(stage.ResearchConfiguration())
    mutate(record)
    with pytest.raises(ValueError):
        stage.ResearchConfiguration.from_record(record)


@pytest.mark.parametrize("revision,nondefault", [(0, False), (1, False), (3, False), (3, True)])
def test_fresh_cli_passes_every_configuration_field(tmp_path, monkeypatch, revision, nondefault):
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setattr(commands, "_default_artifacts_runs_dir", lambda: tmp_path / "runs")
    monkeypatch.setattr("pipeline.ai.config._codex_ready", lambda _: True)
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings())
    captured = {}

    def execute(source, output, **kwargs):
        captured.update(kwargs)
        guide = kwargs["config"].publication_format == "guide-v2"
        report = {"schema_version": "guide_preview_report.v2" if guide else "research_report.v1",
                  "route": "research-guide-preview" if guide else "research-preview", "complete": True, "pages": {}}
        atomic_json(output / ("guide-report.json" if guide else "research-report.json"), report)
        return resolve_research_result(output, report, publication_format=kwargs["config"].publication_format)

    monkeypatch.setattr(commands, "execute_research", execute)
    config = stage.ResearchConfiguration(publication_format="guide-v2", max_output_tokens=10000, guide_revision_limit=revision)
    options = ["--guide-revision-limit", str(revision)]
    if nondefault:
        config = stage.ResearchConfiguration(codex_run_max_calls=600, codex_run_max_tokens=80000000,
            orientation_chars=14000, read_chars=15000, research_turns=220, boundary_turns=52, writer_turns=13,
            review_turns=44, initial_research_turns=80, targeted_research_turns=22, boundary_check_turns=12,
            review_check_turns=11, max_revisits=1, guide_revision_limit=revision, deadline_seconds=10800,
            research_input_target=200000, editorial_input_target=220000, max_output_tokens=32768,
            max_input_tokens=256000, publication_format="guide-v2", coordinate_provider="live-wowhead",
            author_variant="separate", compare_direct=True, live_sources=True, acquisition_mode="rendered_html",
            source_max_actions=500, source_max_attempts=90)
        aliases = {"codex_run_max_calls": "run_max_calls", "codex_run_max_tokens": "run_max_tokens"}
        options = []
        for name, value in asdict(config).items():
            option = "--" + aliases.get(name, name).replace("_", "-")
            options.extend([option] if value is True else (["--no-" + option[2:]] if value is False else [option, str(value)]))
    result = CliRunner().invoke(cli.app, ["research-preview", "--source-run", str(source),
        *options, "--request-timeout-seconds", "1800"])
    assert result.exit_code == 0, result.output
    assert asdict(captured["config"]) == asdict(config)
    assert captured["settings"].request_timeout_seconds == 1800


@pytest.mark.parametrize("failure", ["old_timeout", "missing_config", "terminal", "uncertain", "expired", "missing_runtime", "missing_ledger", "source_changed"])
def test_resume_rejection_is_read_only_and_precedes_client(tmp_path, monkeypatch, failure):
    output, campaign_root, config = make_resume(tmp_path, monkeypatch)
    campaign_path = campaign_root / "shared.json"
    if failure == "old_timeout":
        edit_frozen(output, lambda f: f["client"]["execution"].pop("request_policy"))
    elif failure == "missing_config":
        edit_frozen(output, lambda f: f["configuration"].pop("guide_revision_limit"))
    elif failure in {"terminal", "uncertain"}:
        campaign = json.loads(campaign_path.read_text())
        if failure == "terminal":
            campaign["runs"][output.name]["status"] = "incomplete"
        else:
            campaign["operations"]["uncertain"] = {"status": "outcome_unknown"}
        atomic_json(campaign_path, campaign)
    elif failure == "expired":
        state = json.loads((output / "runtime-state.json").read_text())
        state["deadline"] = 0
        atomic_json(output / "runtime-state.json", state)
    elif failure == "missing_runtime":
        (output / "runtime-state.json").unlink()
    elif failure == "missing_ledger":
        campaign_path.unlink()
    elif failure == "source_changed":
        atomic_json(tmp_path / "source/source_snapshots.json", [{"changed": True}])
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(service, "CodexResearchClient", lambda *a, **k: pytest.fail("No client for invalid resume"))
    with pytest.raises((ValueError, OSError, ResearchRuntimeError)) as error:
        service.execute_research(tmp_path / "source", output, run_id=output.name,
            settings=AISettings(), campaign_id="shared", campaign_root=campaign_root, config=config, resume=True)
    if failure == "old_timeout":
        assert "saved_request_timeout_unrecorded" in str(error.value)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def test_service_restores_profile_without_resetting_deadline_or_accounting(tmp_path, monkeypatch):
    output, campaign_root, config = make_resume(tmp_path, monkeypatch)
    saved = service.load_research_resume(output, campaign_root)
    runtime_before = (output / "runtime-state.json").read_bytes()
    captured = {}
    monkeypatch.setattr("pipeline.ai.config._codex_ready", lambda _: True)

    def client(ledger, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(service, "CodexResearchClient", client)
    monkeypatch.setattr(stage, "_settings", lambda _: saved.client_record)

    def engine(source, target, **kwargs):
        assert kwargs["resume"] and kwargs["config"] == config
        assert (output / "runtime-state.json").read_bytes() == runtime_before
        report = {"schema_version": "guide_preview_report.v2", "route": "research-guide-preview",
                  "complete": False, "status": "incomplete", "pages": {"missing": {"complete": False}}}
        atomic_json(target / "guide-report.json", report)
        return report

    monkeypatch.setattr(service, "run_research_preview", engine)
    settings = AISettings(model=saved.model, reasoning_effort=saved.reasoning_effort,
        codex_executable=saved.executable, request_timeout_seconds=saved.timeout_seconds)
    kwargs = dict(run_id=output.name, settings=settings, campaign_id=saved.campaign_id, campaign_root=campaign_root,
        config=config, campaign_max_calls=saved.campaign_max_calls, campaign_max_tokens=saved.campaign_max_tokens, resume=True)
    with pytest.raises(ValueError, match="settings changed"):
        service.execute_research(saved.source_run, output, **{**kwargs, "settings": replace(settings, request_timeout_seconds=600)})
    assert not captured
    result = service.execute_research(saved.source_run, output, **kwargs)
    assert captured["timeout_seconds"] == 1800
    assert result.report_path == output / "guide-report.json" and result.bundle_path is None
    assert (output / "runtime-state.json").read_bytes() == runtime_before
    assert json.loads((campaign_root / "shared.json").read_text())["runs"][output.name]["status"] == "incomplete"


def test_interrupted_whole_service_resumes_same_receipt_and_original_deadline(tmp_path, monkeypatch):
    from research_fakes import ScriptedCodex
    from test_research_stage import _Provider, _sources

    # Build and replay an old receipt with a scripted transport only. Real public
    # service and stage retirement are exercised without these fixture seams.
    monkeypatch.setattr(service, "reject_legacy_aag_generation", lambda: None)
    monkeypatch.setattr(stage, "reject_legacy_aag_generation", lambda: None)

    source = _sources(tmp_path / "source")
    output, campaign_root = tmp_path / "runs/research-codex-interrupted", tmp_path / "codex/campaigns"
    provider = _Provider()
    interrupted = False
    seen_timeouts = []
    executable = tmp_path / "fixture-native.exe"

    class ProfiledScripted(ScriptedCodex):
        def __init__(self, ledger, **kwargs):
            super().__init__(ledger, provider)
            self.timeout_seconds = kwargs["timeout_seconds"]
            seen_timeouts.append(self.timeout_seconds)

        def execution_record(self):
            return {**super().execution_record(), "executable": str(executable), "request_policy": {
                "schema_version": "native_request_policy.v1", "request_timeout_seconds": self.timeout_seconds,
                "deadline_policy": "clamp_to_original_absolute_deadline"}}

        def perform_model_turn(self, body, **kwargs):
            nonlocal interrupted
            turn = super().perform_model_turn(body, **kwargs)
            if not interrupted:
                interrupted = True
                raise KeyboardInterrupt("Process loss after durable settled receipt")
            return turn

    monkeypatch.setattr(service, "CodexResearchClient", ProfiledScripted)
    monkeypatch.setattr("pipeline.ai.config._codex_ready", lambda _: True)
    config = stage.ResearchConfiguration(author_variant="separate", max_output_tokens=10000)
    settings = AISettings(codex_executable=executable, request_timeout_seconds=1800)
    kwargs = dict(run_id=output.name, settings=settings, campaign_id="shared", campaign_root=campaign_root,
                  config=config, campaign_max_calls=1200, campaign_max_tokens=40000000)
    with pytest.raises(KeyboardInterrupt):
        service.execute_research(source, output, **kwargs)
    state_before = json.loads((output / "runtime-state.json").read_text())
    campaign_before = json.loads((campaign_root / "shared.json").read_text())
    prior_operations = dict(campaign_before["operations"])
    assert len(prior_operations) == 1 and len(provider.requests) == 1
    saved = service.load_research_resume(output, campaign_root)
    result = service.execute_research(saved.source_run, output, **kwargs, resume=True)
    assert result.complete and seen_timeouts == [1800, 1800]
    state_after = json.loads((output / "runtime-state.json").read_text())
    assert state_after["deadline"] == state_before["deadline"]
    for counter, operations in state_before["counted_operations"].items():
        assert state_after["counted_operations"][counter][:len(operations)] == operations
    campaign_after = json.loads((campaign_root / "shared.json").read_text())
    assert all(campaign_after["operations"][key] == value for key, value in prior_operations.items())
    assert len(campaign_after["operations"]) == len(provider.requests)


def make_result(tmp_path, *, saved=False):
    output = tmp_path / "run"
    frozen = {"run_id": "run", "configuration": {"publication_format": "guide-v2"}}
    report = {"schema_version": "saved_pilot_diagnostic_report.v3" if saved else "guide_preview_report.v2",
        "run_id": "run", "frozen_digest": digest(frozen), "complete": False,
        "status": "incomplete", "pages": {"missing": {"complete": False}, "lost": {"page": "guides/lost.json"}},
        "catalog_blockers": ["publication pending"]}
    if not saved:
        report["route"] = "research-guide-preview"
    artifacts = {}
    if saved:
        report.pop("frozen_digest")
        report.update(classification="Saved diagnostic", checkpoint_manifest_sha256="a" * 64)
        lineage = {"schema_version": "saved_pilot_diagnostic_protocol.v3", "classification": report["classification"],
                   "run_id": "run", "checkpoint_manifest_sha256": report["checkpoint_manifest_sha256"]}
        atomic_json(output / "checkpoint-lineage.json", lineage)
        artifacts["checkpoint-lineage.json"] = sha256((output / "checkpoint-lineage.json").read_bytes()).hexdigest()
    atomic_json(output / "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": artifacts})
    atomic_json(output / "guide-report.json", report)
    return output


@pytest.mark.parametrize("saved", [False, True])
def test_status_reads_selected_guide_without_import_or_client(tmp_path, monkeypatch, saved):
    output = make_result(tmp_path, saved=saved)
    from pipeline.evaluation import importers

    monkeypatch.setattr(importers, "import_archives", lambda *a, **k: pytest.fail("Status cannot import"))
    monkeypatch.setattr(service, "CodexResearchClient", lambda *a, **k: pytest.fail("Status cannot create client"))
    before = {p: p.read_bytes() for p in output.rglob("*") if p.is_file()}
    result = cli._research_status(output)
    assert result["report"] == str(output / "guide-report.json")
    assert result["route"] == ("saved-research-continuation" if saved else "research-guide-preview")
    assert result["complete"] is False and result["release_certified"] is False
    assert result["pages"]["lost"]["manuscript_available"] is False
    assert {p: p.read_bytes() for p in output.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("bad", ["both", "missing", "schema", "binding", "escape", "hash"])
def test_saved_result_conflicts_fail(tmp_path, bad):
    output = make_result(tmp_path)
    path = output / "guide-report.json"
    report = json.loads(path.read_text())
    if bad == "both":
        atomic_json(output / "research-report.json", {})
    elif bad == "missing":
        path.unlink()
    elif bad == "schema":
        report["schema_version"] = "research_report.v1"
    elif bad == "binding":
        report["frozen_digest"] = "changed"
    elif bad == "escape":
        report["pages"]["lost"]["page"] = "../escape.json"
    elif bad == "hash":
        manifest = json.loads((output / "run-manifest.json").read_text())
        manifest["artifacts"]["guide-report.json"] = "changed"
        atomic_json(output / "run-manifest.json", manifest)
    if bad != "missing":
        atomic_json(path, report)
    with pytest.raises((ValueError, OSError)):
        read_research_result(output)
