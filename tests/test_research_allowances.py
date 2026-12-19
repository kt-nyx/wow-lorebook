"""Generous exploration limits retain finite scopes and exact saved settings."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
import pytest
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_boundary_routing import _BlockedRetrieval
from test_research_execution_profile import edit_frozen, make_resume
from test_research_stage import _run
from typer.testing import CliRunner

from pipeline.ai.config import AISettings
from pipeline.cli import app
from pipeline.research import commands
from pipeline.research.results import resolve_research_result
from pipeline.research.runtime import atomic_json
from pipeline.research.stage import ResearchConfiguration, _Run


class _LongTargetedResearch(_BlockedRetrieval):
    def __init__(self) -> None:
        super().__init__()
        self.targeted_actions: dict[str, int] = defaultdict(int)
        self.recheck_actions: dict[str, int] = defaultdict(int)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        packet = json.loads(body["input"][0]["content"])
        page = packet["subject"]["id"]
        if body["tools"][-1]["name"] == "submit_notes" and "boundary_questions" in packet:
            if self.targeted_actions[page] < 5 and len(body["tools"]) > 1:
                self.targeted_actions[page] += 1
                self.requests.append(body)
                return self._response("search_sources", {"query": "institution", "limit": 1})
        if (body["tools"][-1]["name"] == "submit_boundary_check"
                and self.boundaries.get(page) == 1 and self.recheck_actions[page] < 3 and len(body["tools"]) > 1):
            self.recheck_actions[page] += 1
            self.requests.append(body)
            return self._response("search_sources", {"query": "institution", "limit": 1})
        return super().__call__(request)


def test_targeted_scope_can_use_five_source_actions_before_submission(tmp_path: Path) -> None:
    """Increasing the lifetime alone must not leave the old three-decision cap."""
    provider = _LongTargetedResearch()
    report, _, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    assert provider.targeted_actions == {"zone-grove": 5, "instance-school": 5}
    assert provider.recheck_actions == {"zone-grove": 3, "instance-school": 3}


def test_scope_allocations_preserve_targeted_room_and_fresh_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    allocations: dict[str, list[int]] = defaultdict(list)
    phase = _Run.phase

    def observed(run: _Run, page: str, name: str, *args: Any, **kwargs: Any) -> Any:
        allocations[name].append(kwargs["max_turns"])
        return phase(run, page, name, *args, **kwargs)

    monkeypatch.setattr(_Run, "phase", observed)
    report, _, _, _ = _run(tmp_path, _BlockedRetrieval())
    assert report["complete"]
    assert allocations["research-notes"] == [10, 10]
    assert allocations["boundary"] == [4, 4]
    assert allocations["boundary-research-1"] == [6, 6]
    assert allocations["boundary-recheck-1"] == [4, 4]
    assert allocations["review-0"] == [4, 4]
    config = ResearchConfiguration()
    assert config.research_turns - config.initial_research_turns >= 2 * config.targeted_research_turns + 2


@pytest.mark.parametrize("historical", [False, True])
def test_resume_forwards_entire_frozen_profile_without_default_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, historical: bool,
) -> None:
    """The real loader restores every field; incomplete history gains no defaults."""
    config = ResearchConfiguration(
        codex_run_max_calls=77, codex_run_max_tokens=2345678,
        research_turns=19, boundary_turns=7, review_turns=6, writer_turns=3,
        initial_research_turns=9, targeted_research_turns=5, boundary_check_turns=2, review_check_turns=2,
        orientation_chars=6789, read_chars=2345, research_input_target=32000,
        editorial_input_target=37000, max_revisits=1, deadline_seconds=4567,
        max_output_tokens=8765, live_sources=True, source_max_actions=88, source_max_attempts=22,
        guide_revision_limit=3,
    )
    output, campaign, _ = make_resume(tmp_path, monkeypatch, config=config)
    if historical:
        def old_profile(frozen):
            for key in ("initial_research_turns", "targeted_research_turns", "boundary_check_turns", "review_check_turns"):
                frozen["configuration"].pop(key)
            frozen["client"]["execution"].pop("request_policy")
        edit_frozen(output, old_profile)
    before = {(output / "run-manifest.json"): (output / "run-manifest.json").read_bytes(),
              (campaign / "shared.json"): (campaign / "shared.json").read_bytes()}
    monkeypatch.setattr(commands, "_default_artifacts_runs_dir", lambda: output.parent)
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings())
    captured: dict[str, Any] = {}

    def execute(source, directory, **kwargs):
        captured.update(kwargs, source=source, directory=directory)
        report = {"schema_version": "research_report.v1", "route": "research-preview", "complete": True, "pages": {}}
        atomic_json(directory / "research-report.json", report)
        return resolve_research_result(directory, report, publication_format="legacy-v1")

    def cli_reentry(**kwargs):
        raise AssertionError("Resume re-entered the hand-forwarded CLI")

    monkeypatch.setattr(commands, "research_preview", cli_reentry)
    monkeypatch.setattr(commands, "execute_research", execute)
    result = CliRunner().invoke(app, ["research-resume", output.name])
    if historical:
        assert result.exit_code != 0 and "saved_request_timeout_unrecorded" in result.output
        assert captured == {}
        assert all(path.read_bytes() == data for path, data in before.items())
        return
    assert result.exit_code == 0, result.output
    assert asdict(captured["config"]) == asdict(config)
    assert captured["settings"].request_timeout_seconds == 1800
    assert captured["campaign_max_calls"] == 100 and captured["campaign_max_tokens"] == 5000000
    assert captured["resume"] is True and captured["run_id"] == output.name
