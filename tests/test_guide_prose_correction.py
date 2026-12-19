"""One reviewed body field can return without repeating its accepted caption or owners."""
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_planning_correction import request_for
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai import codex_research_client
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_correction_inputs import (
    load_parent_inputs,
    prose_correction_checkpoint,
)
from pipeline.research.guide_corrections import execute_guide_correction
from pipeline.research.models import Finding
from pipeline.research.results import read_research_result


class MissingMeaningRunner(StoryPrefixQualityRunner):
    def response(self, prompt):
        value = super().response(prompt)
        if value["name"] == "submit_guide_body":
            value["arguments"]["page"]["history_sections"][0]["body"]["text"] = "The Grove has an institution."
        if value["name"] == "submit_guide_source_review":
            packet = json.loads(prompt["conversation"][0]["content"])
            value["arguments"].update(disposition="revise", findings=[Finding(key="institution-purpose",
                code="retained-meaning", severity="material", evidence_ids=[],
                targets=[dict(kind="page", key=packet["public_page"]["zone_id"], field_or_null="/history_sections/0/body/text")],
                explanation="The selected institutional meaning needs its original supported purpose restored.",
                requested_action="rewrite", next_question_or_null=None).model_dump(mode="json")])
        return value


@pytest.fixture(scope="module", params=["pass", "outside"])
def prose_parent(tmp_path_factory, request):
    patch = pytest.MonkeyPatch()
    base = tmp_path_factory.mktemp("prose-parent")
    campaigns = base / "campaigns"
    original = guide_catalog_fixture.run_guide_preview
    patch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaigns / (campaign_id + ".json"), campaign_id, **kwargs))
    patch.setattr(guide_catalog_fixture, "PairRunner", MissingMeaningRunner)
    patch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
        original(*args, **{**kwargs, "quality_contract": "guide_quality.v1",
            "config": replace(kwargs["config"], guide_revision_limit=0, review_turns=48)}))
    from pipeline.research.stage import _Run

    phase = _Run.phase

    def zone_only(run, subject, name, *args, **kwargs):
        if subject == "instance-school" and name.startswith("guide-public-selection"):
            raise OSError("Known fixture stop before unrelated instance composition")
        return phase(run, subject, name, *args, **kwargs)

    patch.setattr(_Run, "phase", zone_only)
    try:
        parent = guide_catalog_fixture.complete_pair(base / "parent", patch)
        parent.ledger.close_run(parent.directory.name, "incomplete")
        assert not parent.report["complete"]
        loaded = load_parent_inputs(parent.directory, "zone-grove", seed_root=base / "seed")
        scope, _, _ = prose_correction_checkpoint(loaded)
        assert scope.body_fields == ("/history_sections/0/body/text",)
        return SimpleNamespace(directory=parent.directory, loaded=loaded, ledger=parent.ledger,
            executable=parent.directory.parent / "codex.exe", campaigns=campaigns, mode=request.param)
    finally:
        patch.undo()


def test_native_body_return_retains_caption_and_owners_then_reviews_and_cold_reopens(prose_parent, tmp_path, monkeypatch, correction):
    parent = prose_parent
    request, path, settings, _, _ = request_for(parent, tmp_path, monkeypatch, correction, owner="prose")

    class CorrectingRunner(StoryPrefixQualityRunner):
        def response(self, prompt):
            if parent.mode == "outside" and prompt["enabled_actions"][-1]["name"] == "submit_guide_body":
                prompt = deepcopy(prompt)
                prompt["conversation"] = [row for row in prompt["conversation"] if not (
                    row.get("type") == "function_call_output" and "changed untouched prose fields" in row.get("output", ""))]
            value = super().response(prompt)
            if value["name"] == "submit_guide_body":
                assert self.calls[-1] == "submit_guide_draft"  # Existing fake body responder adapts the legacy fixture.
                self.calls[-1] = "submit_guide_body"
                value["arguments"]["page"]["history_sections"][0]["body"]["text"] = "The Grove's institution tends ancient trees."
                if parent.mode == "outside":
                    value["arguments"]["page"]["landmarks"][0]["summary"]["text"] = "An unauthorized changed summary."
            return value

    runner = CorrectingRunner()
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    before = (parent.directory / "run-manifest.json").read_bytes()
    operations = deepcopy(json.loads(parent.ledger.path.read_bytes())["operations"])
    result = execute_guide_correction(path, parent.directory, tmp_path / "execution-seed", settings=settings,
        campaign_root=parent.campaigns)
    assert runner.calls[0] == "submit_guide_body"
    output = tmp_path / request.execution.child_run_id
    if parent.mode == "outside":
        assert not result.complete
        assert runner.calls == ["submit_guide_body", "submit_guide_body"]
        successor = json.loads((output / "correction/successor.json").read_bytes())
        assert successor["owner_decision"] == "blocked" and not successor["changes"]
        return
    assert result.complete, result.report
    assert runner.calls.count("submit_guide_body") == 1
    assert not {"submit_guide_caption", "submit_caption_observations", "submit_public_selection",
        "submit_public_selection_check", "submit_guide_plan", "submit_guide_selection", "submit_entry_sources"} & set(runner.calls)
    assert read_research_result(output).complete
    cold = load_parent_inputs(output, "zone-grove", seed_root=tmp_path / "cold")
    assert cold.entries == parent.loaded.entries and cold.selection == parent.loaded.selection
    assert cold.prepared_plan == parent.loaded.prepared_plan
    prior, current = parent.loaded.authoring_artifacts.producer, cold.authoring_artifacts.producer
    assert current.caption_assignment == prior.caption_assignment
    assert current.prepared_caption == prior.prepared_caption and current.caption_phase == prior.caption_phase
    assert current.body_phase.root_id != prior.body_phase.root_id
    successor = json.loads((output / "correction/successor.json").read_bytes())
    assert successor["owner"] == "prose" and successor["owner_decision"] == "accepted"
    assert {(row["target_key"], row["field_name"]) for row in successor["changes"]} == {("/history_sections/0/body/text", "prose")}
    assert before == (parent.directory / "run-manifest.json").read_bytes()
    after = json.loads(parent.ledger.path.read_bytes())["operations"]
    assert all(after[k] == v for k, v in operations.items())
