"""A policy correction reassesses unchanged native meaning, without a new proposer."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_planning_correction import request_for
from test_guide_public_selection_final_amendment import exhausted_parent
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai import codex_research_client
from pipeline.research.guide_correction_inputs import (
    load_parent_inputs,
    prewriting_public_reassessment_checkpoint,
)
from pipeline.research.guide_corrections import execute_guide_correction
from pipeline.research.guide_public_selection import (
    COMBINED_PUBLIC_CONTRACT_INSTRUCTION,
    MATERIAL_OBJECTION_INSTRUCTION,
)
from pipeline.research.results import read_research_result
from pipeline.research.runtime import canonical_bytes


@pytest.fixture(scope="module", params=["pass", "revise", "blocked", "unsupported", "unsafe_prior"])
def review_parent(tmp_path_factory, request):
    import test_guide_public_selection_final_amendment as fixture

    patch = pytest.MonkeyPatch()
    original = fixture.RevisingCoverageRunner

    class UnsafePrior(original):
        def response(self, prompt):
            value = super().response(prompt)
            if value["name"] == "submit_public_selection_check":
                value["arguments"]["decisions"][0]["opening_safe"] = False
            return value

    if request.param == "unsafe_prior":
        patch.setattr(fixture, "RevisingCoverageRunner", UnsafePrior)
    try:
        parent = exhausted_parent.__wrapped__(tmp_path_factory, SimpleNamespace(param="ordinary"))
    finally:
        patch.undo()
    loaded = load_parent_inputs(parent.directory, "zone-grove", seed_root=parent.directory.parent / "review-seed")
    return SimpleNamespace(**vars(parent), loaded=loaded, campaigns=parent.campaign_root, verdict=request.param)


def test_one_blind_check_then_normal_product_or_stop(review_parent, tmp_path, monkeypatch, correction):
    parent = review_parent
    if parent.verdict == "unsafe_prior":
        with pytest.raises(ValueError, match="supported_safe_compatible"):
            prewriting_public_reassessment_checkpoint(parent.loaded)
        return
    request, path, settings, _, _ = request_for(parent, tmp_path, monkeypatch, correction, owner="public_selection")

    class ReassessmentRunner(StoryPrefixQualityRunner):
        review_prompt = None
        instructions = None

        def __call__(self, arguments, **kwargs):
            if "exec" in arguments:
                prompt = json.loads(kwargs["input"])
                if prompt["enabled_actions"][-1]["name"] == "submit_public_selection_check":
                    path = next(value.split("=", 1)[1] for value in arguments if value.startswith("model_instructions_file="))
                    self.instructions = Path(json.loads(path)).read_text()
            return super().__call__(arguments, **kwargs)

        def response(self, prompt):
            value = super().response(prompt)
            if value["name"] == "submit_public_selection_check":
                self.review_prompt = deepcopy(prompt)
                if parent.verdict != "pass":
                    value["arguments"].update(disposition="blocked" if parent.verdict == "blocked" else "revise",
                        no_missing_important_meaning=False, findings=["The current retained claim has a material defect."])
                    if parent.verdict == "unsupported":
                        value["arguments"]["decisions"][0]["source_supported"] = False
            return value

    runner = ReassessmentRunner()
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    before = (parent.directory / "run-manifest.json").read_bytes()
    operations = deepcopy(json.loads(parent.ledger.path.read_bytes())["operations"])
    scope, _, _ = prewriting_public_reassessment_checkpoint(parent.loaded)
    result = execute_guide_correction(path, parent.directory, tmp_path / "execution-seed", settings=settings,
        campaign_root=parent.campaigns)
    output = tmp_path / request.execution.child_run_id
    assert runner.calls[0] == "submit_public_selection_check"
    assert runner.calls.count("submit_public_selection_check") == 1
    assert "submit_public_selection" not in runner.calls
    prompt = runner.review_prompt
    assert MATERIAL_OBJECTION_INSTRUCTION in runner.instructions
    assert COMBINED_PUBLIC_CONTRACT_INSTRUCTION in runner.instructions
    assert "prior_assessment" not in json.dumps(prompt)
    assert "Clarify the institutional purpose" not in json.dumps(prompt)
    assert json.loads((output / "runtime-state.json").read_bytes())["deadline"] == scope.absolute_deadline_unix
    successor = json.loads((output / "correction/successor.json").read_bytes())
    assert successor["schema_version"] == "guide_decision_successor.v2"
    if parent.verdict == "pass":
        assert result.complete, result.report
        assert read_research_result(output).complete
        receipt = json.loads((output / "editorial/zone-grove/guide-public-selection-producers.json").read_bytes())
        assert receipt["proposal"] == scope.prior_proposal.model_dump(mode="json")
        assert receipt["assessment"]["path"].endswith("guide-public-selection-reassessment-check.json")
        cold = load_parent_inputs(output, "zone-grove", seed_root=tmp_path / "cold")
        assert cold.entries == parent.loaded.entries and cold.selection == parent.loaded.selection
        assert {row["field_name"] for row in successor["changes"]} == {"public_selection"}
        assert cold.prepared_draft is not None
    else:
        assert not result.complete
        assert runner.calls == ["submit_public_selection_check"]
        assert successor["owner_decision"] == "blocked" and successor["selected_result"] == "parent"
    assert before == (parent.directory / "run-manifest.json").read_bytes()
    after = json.loads(parent.ledger.path.read_bytes())["operations"]
    assert all(after[k] == v for k, v in operations.items())
    changed = request.model_dump(mode="json")
    changed["execution"]["child_run_id"] += "-sibling"
    changed["execution"]["output_path"] += "-sibling"
    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation

    allocation = shared_original_correction_allocation(parent.loaded.owner_inputs,
        parse_correction_request_json(canonical_bytes(changed)), parent.ledger.path)
    changed["execution"]["configuration"].update(allocation["remaining"])
    path.write_bytes(canonical_bytes(changed))
    calls = len(runner.calls)
    with pytest.raises(ValueError, match="consumed|claimed|changed|transaction"):
        execute_guide_correction(path, parent.directory, tmp_path / "sibling-seed", settings=settings,
            campaign_root=parent.campaigns)
    assert len(runner.calls) == calls
