"""Frozen ordinary resume advances only a known terminal component failure.

As in the quality-workflow fixture, initial source-owner persistence is explicitly
prequalified. Native component calls, accounting, cold phase replay, composition
and all final reviews use production implementations with local transport.
"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest
import test_guide_quality_workflow as fixture
from test_codex_research_client import Runner

import pipeline.research.guide_owner_inputs as owners
from pipeline.research.guide_workflow import compose_guide
from pipeline.research.runtime import ResearchRuntimeError


def recovery_case(tmp_path, monkeypatch, mode):
    captured = {}
    prepare, planning, native = fixture._prepare, owners.verified_current_planning_inputs, Runner.__call__
    reject = {"enabled": mode in {"body", "caption", "body-exhausted"}}

    def capture_prepare(*args, **kwargs):
        if mode in {"body", "body-exhausted", "source-gap"}:
            args = list(args)
            args[5] = replace(args[5], writer_turns=4 if mode == "body" else 3)
        run = prepare(*args, **kwargs)
        captured.update(run=run, args=args, kwargs=kwargs)
        return run

    def capture_planning(*args, **kwargs):
        result = planning(*args, **kwargs)
        captured["planning"] = result
        return result

    def rejected_component(self, arguments, **kwargs):
        captured["runner"] = self
        if (reject["enabled"] and "exec" in arguments
                and self.action.get("name") == "submit_guide_" + mode.split("-")[0]):
            payload = self.action["arguments"]
            if mode.startswith("body"):
                payload["field_evidence"][0]["evidence_ids"] = ["unread-component-proof"]
            else:
                payload["evidence_ids"] = ["unread-component-proof"]
        if mode == "unknown-body" and "exec" in arguments and self.action.get("name") == "submit_guide_body":
            self.interrupted_start_only = True
        return native(self, arguments, **kwargs)

    monkeypatch.setattr(fixture, "_prepare", capture_prepare)
    monkeypatch.setattr(owners, "verified_current_planning_inputs", capture_planning)
    monkeypatch.setattr(Runner, "__call__", rejected_component)
    if mode in {"body", "body-exhausted", "unknown-body"}:
        with pytest.raises(ResearchRuntimeError):
            fixture.quality_case(tmp_path, monkeypatch)
    else:
        result = fixture.quality_case(tmp_path, monkeypatch, missing_caption=mode == "source-gap")[3]
        assert result["status"] == "incomplete" and not result["complete"]
    reject["enabled"] = False
    captured["runner"].missing_caption = False
    captured["runner"].interrupted_start_only = False
    captured["prepare"] = prepare
    return captured


def frozen_resume(case):
    case["run"].sources.close()
    arguments = list(case["args"])
    arguments[6] = True
    run = case["prepare"](*arguments, **case["kwargs"])
    case["run"] = run
    # Restore the initial fixture's actual reads before entering its prequalified
    # owner seam. Ordinary discovery replay performs these reads itself.
    fixture.basis_inputs(run.library)
    retained = case["planning"]
    owner, basis = retained.owner_inputs, retained.owner_inputs.basis
    extras = {"candidate_inventory": basis.inventory.model_dump(mode="json"),
        "selection_proposal": owner.selection_proposal.model_dump(mode="json"), "child_type_evidence_ids": [],
        "independent_cast": None, "story_decisions": None, "qualified_story_cards": [], "map_resolutions": {}}
    result = compose_guide(run, basis, owner.selection, depiction_key=basis.inventory.depiction_key,
        extra_packet=extras, owner_inputs=owner, planning_inputs=retained)
    return run, result


@pytest.mark.parametrize("mode", ["body", "caption", "source-gap"])
def test_frozen_resume_recovers_only_failed_component_and_preserves_original_resources(tmp_path, monkeypatch, mode):
    case = recovery_case(tmp_path, monkeypatch, mode)
    run, runner = case["run"], case["runner"]
    original_limits, deadline = dict(run.state.data["limits"]), run.state.data["deadline"]
    role = "zone-grove-writer"
    counted = list(run.state.data["counted_operations"][role])
    charges = {operation: run.ledger.operation(run.run_id, operation) for operation in counted}
    counterpart = "caption" if mode == "body" else "body"
    prefix = "editorial/zone-grove/"
    component_path = prefix + "guide-prepared-" + counterpart + "-0.json"
    originals = {path: (run.directory / path).read_bytes() for path in run.manifest["artifacts"]
        if path.startswith(prefix + "guide-" + ("body" if mode == "body" else "caption") + "-0")}
    originals[component_path] = (run.directory / component_path).read_bytes()
    producer = json.loads(originals[component_path])["producer"]
    before = list(runner.terminals)
    try:
        run, result = frozen_resume(case)
        assert result["status"] == "preview_ready" and result["complete"], result
        new = runner.terminals[len(before):]
        assert new.count("submit_guide_" + ("body" if mode == "body" else "caption")) == 1
        assert "submit_guide_" + counterpart not in new
        assert new.count("submit_caption_observations") == (1 if mode == "source-gap" else 0)
        assert new.count("submit_caption_observation_check") == (1 if mode == "source-gap" else 0)
        assert new.count("submit_guide_source_review") == 1 and new.count("submit_guide_reader_review") == 6
        composition = json.loads((run.directory / (prefix + "guide-composition-0.json")).read_bytes())
        assert composition[counterpart + "_producer"] == producer
        assert "-attempt-1.json" in composition[("body" if mode == "body" else "caption") + "_producer"]["artifact_path"]
        assert all((run.directory / path).read_bytes() == value for path, value in originals.items())
        assert run.state.data["limits"] == original_limits and run.state.data["deadline"] == deadline
        assert run.state.data["counters"][role] == len(counted) + 1
        assert all(run.ledger.operation(run.run_id, operation) == charge for operation, charge in charges.items())
        # The now-complete recovery is itself ordinary exact replay.
        before = list(runner.terminals)
        run, result = frozen_resume(case)
        assert result["status"] == "preview_ready" and runner.terminals == before
    finally:
        case["run"].sources.close()


@pytest.mark.parametrize("mode", ["unknown-body", "body-exhausted"])
def test_frozen_resume_cannot_advance_unknown_execution_or_exhausted_writer(tmp_path, monkeypatch, mode):
    case = recovery_case(tmp_path, monkeypatch, mode)
    run, runner = case["run"], case["runner"]
    before = list(runner.terminals)
    original_state = json.loads(run.state.path.read_bytes())
    prefix = "editorial/zone-grove/"
    originals = {path: (run.directory / path).read_bytes() for path in run.manifest["artifacts"]
        if path.startswith(prefix)}
    role = "zone-grove-writer"
    operations = list(original_state["counted_operations"][role])
    charges = {operation: run.ledger.operation(run.run_id, operation) for operation in operations}
    if mode == "unknown-body":
        assert charges[operations[-1]]["status"] == "outcome_unknown"
    else:
        assert original_state["counters"][role] == original_state["limits"][role] == 3
    try:
        with pytest.raises(ResearchRuntimeError):
            frozen_resume(case)
        run = case["run"]
        assert runner.terminals == before
        assert not any("guide-body-0-attempt-" in path for path in run.manifest["artifacts"])
        assert all((run.directory / path).read_bytes() == value for path, value in originals.items())
        assert json.loads(run.state.path.read_bytes()) == original_state
        assert all(run.ledger.operation(run.run_id, operation) == charge for operation, charge in charges.items())
    finally:
        case["run"].sources.close()
