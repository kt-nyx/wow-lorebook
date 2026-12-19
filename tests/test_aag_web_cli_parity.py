"""Public CLI keeps nondefault full-guide settings and parent-run ownership."""
from __future__ import annotations

import json
import subprocess
import time
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_aag_web_guide_integration import RoleRunner
from test_guide_composition_artifacts import fixture as body_fixture
from typer.testing import CliRunner

from pipeline.aag import execution
from pipeline.aag.guide_adapter import run_aag_for_basis
from pipeline.aag.service import load_aag_result
from pipeline.ai import codex_research_client as codex
from pipeline.cli import app
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes


class NativeRoles(RoleRunner):
    """Only external process is mocked; both real client factories are used."""

    def __call__(self, args, **kwargs):
        previous = self.tool
        if "exec" in args and 'web_search="disabled"' in args:
            self.tool = None
        try:
            result = super().__call__(args, **kwargs)
        finally:
            self.tool = previous
        if args[-2:] == ["debug", "models"]:
            catalog = json.loads(result.stdout)
            catalog["models"][0]["supported_reasoning_levels"].append({"effort": "high"})
            return subprocess.CompletedProcess(args, 0, canonical_bytes(catalog), b"")
        return result


class FullRun:
    def __init__(self, directory, ledger, executable):
        self.directory, self.ledger = directory, ledger
        self.manifest = {"frozen": {"run_id": "full-parent"}, "artifacts": {}}
        self.state = SimpleNamespace(data={"deadline": time.time() + 5000})
        self.client = SimpleNamespace(executable=executable, model=codex.CODEX_MODEL,
            reasoning_effort="high", max_input_tokens=64_000, max_output_tokens=12_000)

    def save_exact(self, relative, raw):
        path = self.directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            assert path.read_bytes() == raw
        else:
            path.write_bytes(raw)
        self.manifest["artifacts"][relative] = sha256(raw).hexdigest()

    def save(self, relative, value):
        self.save_exact(relative, canonical_bytes(value) + b"\n")


def configured_full(tmp_path, monkeypatch):
    basis = body_fixture(tmp_path / "body", monkeypatch).base.f.basis
    native = tmp_path / "native"
    native.mkdir()
    executable = native / "codex.exe"
    executable.write_bytes(b"nondefault full and CLI native fixture")
    monkeypatch.setattr(codex, "QUALIFIED_DESKTOP_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setenv("CODEX_HOME", str(native / "auth-home"))
    runner = NativeRoles(input_tokens=1000, output_tokens=200)
    monkeypatch.setattr(subprocess, "run", runner)
    ledger = CodexCampaignLedger(native / "ledger.json", "cli-parity",
        max_calls=1000, max_tokens=40_000_000)
    ledger.attach_run("full-parent", max_calls=300, max_tokens=20_000_000)
    monkeypatch.setattr("pipeline.aag.commands._existing_ledger", lambda campaign: ledger)
    monkeypatch.setattr("pipeline.ai.config.load_ai_settings", lambda: SimpleNamespace(
        enabled=True, codex_executable=executable, model=codex.CODEX_MODEL, reasoning_effort="medium"))
    return basis, FullRun(tmp_path / "full", ledger, executable), ledger, runner


def native_requests(result):
    row = result.latest_round
    return [json.loads((Path(operation.receipt_path).parent / "codex-request.json").read_bytes())
        for operation in (row.author_operation, row.reader_operation, row.checker_operation)]


@pytest.mark.parametrize("purpose_policy,trial", [("aag_web_author.v4", False),
    ("aag_web_author.v11", False), ("aag_web_author.v11", True), ("aag_web_author.v12", True),
    ("aag_web_author.v13", True), ("aag_web_author.v14", True)])
def test_public_cli_copies_only_execution_settings_and_matches_actual_nondefault_full_requests(tmp_path, monkeypatch, purpose_policy, trial):
    basis, full, ledger, runner = configured_full(tmp_path, monkeypatch)
    if trial:
        from pipeline.aag.contracts import AagTrialSelection

        full.manifest["frozen"]["aag_trial_selection"] = AagTrialSelection(purpose_policy=purpose_policy).model_dump(mode="json")
        full.manifest["frozen"]["aag_pipeline"] = "aag_web.v1"
        from pipeline.research.guide_workflow import run_source_ready_at_a_glance

        monkeypatch.setattr("pipeline.research.guide_workflow.record_partial_output", lambda *args, **kwargs: None)
        component = run_source_ready_at_a_glance(full, basis)
    else:
        component = run_aag_for_basis(full, basis, purpose_policy=purpose_policy)
    child = full.directory / component.result_base_dir
    original = load_aag_result(child)
    assert original.client_profiles["web"]["profile"] == ("aag_web_execution.v2" if trial else "aag_web_execution.v1")
    assert original.latest_round.reader.schema_version == ("aag_web_reader_assessment.v2" if purpose_policy in {"aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14"} else "aag_web_reader_assessment.v1")
    # Deliberately poison non-setting fields in a copy of the existing record:
    # importing host settings must not import a task, counter, deadline or lore.
    source = json.loads((child / "aag-execution.json").read_bytes())
    source["identity"]["task"] = {"approved_notes": ["OLD_RESEARCH_SENTINEL"]}
    source["identity"]["run_id"] = "OLD_RUN_SENTINEL"
    source["identity"]["config"]["max_executions"] = 1
    source["executions_started"] = ["OLD_EXECUTION_SENTINEL"] * 100
    source["deadline"] = 1
    settings_file = tmp_path / "settings-only" / "aag-execution.json"
    settings_file.parent.mkdir()
    settings_file.write_bytes(canonical_bytes(source))
    task_file, safety_file = tmp_path / "task.json", tmp_path / "safety.json"
    task_file.write_bytes(canonical_bytes(component.assignment.task))
    safety_file.write_bytes(canonical_bytes(component.assignment.safety_context))
    output = tmp_path / "isolated"
    arguments = ["research-section", "--section", "at-a-glance", "--subject-file", str(task_file),
        "--safety-context-file", str(safety_file), "--execution-settings-from", str(settings_file),
        "--output", str(output), "--run-id", "isolated-cli", "--budget-id", "cli-parity"]
    with monkeypatch.context() as isolated:
        isolated.setattr(subprocess, "run", lambda *_args, **_kw: pytest.fail("inspect reached native authentication"))
        isolated.setattr("pipeline.aag.commands._existing_ledger", lambda *_args: pytest.fail("inspect touched ledger"))
        inspected = CliRunner().invoke(app, [*arguments, "--inspect-only"])
        for flag, conflicting in (("--model", "different-model"), ("--reasoning-effort", "low")):
            refused = CliRunner().invoke(app, [*arguments, flag, conflicting, "--inspect-only"])
            assert refused.exit_code != 0 and "new experiment" in refused.output
    assert inspected.exit_code == 0, inspected.output
    declared = json.loads(inspected.output)
    assert declared["execution_settings"]["max_input_tokens"] == 64_000
    assert declared["execution_settings"]["max_output_tokens"] == 12_000
    assert declared["execution_settings"]["reasoning_effort"] == "high"
    assert declared["author_request"]["payload"] == {"task": component.assignment.task}
    assert "OLD_" not in json.dumps(declared)
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 0, result.output
    standalone = load_aag_result(output)
    assert standalone.ready and standalone.task == original.task
    assert standalone.safety_context == original.safety_context
    assert standalone.execution_config.max_executions == 13
    assert standalone.run_id == "isolated-cli" and len(standalone.executions_started) == 3
    assert standalone.client_profiles == original.client_profiles
    for full_request, isolated_request in zip(native_requests(original), native_requests(standalone), strict=True):
        for key in ("instructions", "payload", "output_schema", "execution"):
            assert isolated_request[key] == full_request[key]
        assert "OLD_" not in json.dumps(isolated_request["payload"])
    assert len(runner.dispatches) == 6
    assert ledger.summary()["runs"]["full-parent"]["status"] == "active"


def test_trial_selector_conflicts_are_rejected_before_native_or_ledger_access(tmp_path, monkeypatch):
    from pipeline.aag.contracts import AagTrialSelection
    from pipeline.aag.guide_adapter import build_aag_task

    basis, full, ledger, runner = configured_full(tmp_path, monkeypatch)
    task, _ = build_aag_task(basis)
    task_file, selector_file = tmp_path / "task.json", tmp_path / "trial.json"
    task_file.write_bytes(canonical_bytes(task.model_dump(mode="json")))
    selection = AagTrialSelection(purpose_policy="aag_web_author.v12")
    selector_file.write_bytes(canonical_bytes(selection.model_dump(mode="json")))
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kw: pytest.fail("Reached native process"))
    monkeypatch.setattr("pipeline.aag.commands._existing_ledger", lambda *_: pytest.fail("Touched ledger"))
    refused = CliRunner().invoke(app, ["research-section", "--section", "at-a-glance",
        "--subject-file", str(task_file), "--trial-selection-file", str(selector_file), "--inspect-only"])
    assert refused.exit_code != 0 and "policy and trial selection disagree" in refused.output
    task_file.write_bytes(canonical_bytes(task.model_copy(update={"purpose_policy": selection.purpose_policy}).model_dump(mode="json")))
    missing = CliRunner().invoke(app, ["research-section", "--section", "at-a-glance",
        "--subject-file", str(task_file), "--inspect-only"])
    assert missing.exit_code != 0 and "editorial trial policy" in missing.output and "selection" in missing.output
    full.manifest["frozen"]["aag_trial_selection"] = selection.model_dump(mode="json")
    with pytest.raises(ValueError, match="policy and trial selection disagree"):
        run_aag_for_basis(full, basis, purpose_policy="aag_web_author.v4")


@pytest.mark.parametrize("trial", [False, True])
def test_public_cli_continues_only_unfinished_role_without_resetting_or_closing_parent(tmp_path, monkeypatch, trial):
    basis, full, ledger, runner = configured_full(tmp_path, monkeypatch)
    if trial:
        from pipeline.aag.contracts import AagTrialSelection

        full.manifest["frozen"]["aag_trial_selection"] = AagTrialSelection(purpose_policy="aag_web_author.v12").model_dump(mode="json")
    ledger.protect("full-parent", "unrelated-body-review", 2, tokens_per_call=10_000)
    original_factory = execution.build_aag_clients
    interrupted = [False]

    def one_known_local_failure(run, **kwargs):
        web, reader = original_factory(run, **kwargs)
        invoke = web.run_json

        def call(**kwargs):
            if kwargs["role"].endswith("checker") and not interrupted[0]:
                interrupted[0] = True
                # Known pre-dispatch failure, not an uncertain native call.
                raise ResearchRuntimeError("Known local checker admission fixture failure")
            return invoke(**kwargs)

        monkeypatch.setattr(web, "run_json", call)
        return web, reader

    monkeypatch.setattr(execution, "build_aag_clients", one_known_local_failure)
    component = run_aag_for_basis(full, basis)
    child = full.directory / component.result_base_dir
    before = load_aag_result(child)
    assert before.state == "execution_failed" and before.latest_round.reader is not None
    assert len(runner.dispatches) == 2
    parent_before = deepcopy(json.loads(ledger.path.read_bytes())["runs"]["full-parent"])
    arguments = ["research-section", "--section", "at-a-glance", "--from-aag-run", str(child)]
    resumed = CliRunner().invoke(app, arguments)
    assert resumed.exit_code == 0, resumed.output
    after = load_aag_result(child)
    assert after.ready and len(runner.dispatches) == 3
    assert after.task_execution_id == before.task_execution_id and after.deadline == before.deadline
    assert after.latest_round.author_operation == before.latest_round.author_operation
    assert after.latest_round.reader_operation == before.latest_round.reader_operation
    parent_after = json.loads(ledger.path.read_bytes())["runs"]["full-parent"]
    assert parent_after["max_calls"] == parent_before["max_calls"] == 300
    assert parent_after["max_tokens"] == parent_before["max_tokens"] == 20_000_000
    assert parent_after["status"] == "active"
    assert parent_after["protected_calls"]["unrelated-body-review"] == parent_before["protected_calls"]["unrelated-body-review"]
    ledger.close_run("full-parent", "complete")  # The actual owner closes its parent.
    replay = CliRunner().invoke(app, arguments)
    assert replay.exit_code == 0, replay.output
    assert len(runner.dispatches) == 3
    assert json.loads(ledger.path.read_bytes())["runs"]["full-parent"]["status"] == "complete"
