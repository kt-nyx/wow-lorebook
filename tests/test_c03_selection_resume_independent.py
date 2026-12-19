"""Independent accepted-entry recovery checks using the real native archive path.

Only the external subprocess and its request-size observation are simulated.
The normal workflow writes and authenticates every accepted source/cast owner.
"""

from __future__ import annotations

import json
import time
from copy import deepcopy
from hashlib import sha256

import guide_catalog_fixture
import pytest

from pipeline.ai.codex_research_client import CodexInputCounter
from pipeline.research.codex_runtime import CodexCampaignLedger


@pytest.fixture
def selector_stopped_pair(tmp_path, monkeypatch):
    original_client = guide_catalog_fixture._client
    campaign_root = tmp_path / "campaigns"

    def campaign_ledger(_path, campaign_id, **kwargs):
        return CodexCampaignLedger(campaign_root / f"{campaign_id}.json", campaign_id, **kwargs)

    def client_stopping_before_instance_selector(*args, **kwargs):
        client, ledger, runner = original_client(*args, **kwargs)

        def estimated_size(actual):
            prompt = actual["prompt"]
            terminal = prompt["enabled_actions"][-1]["name"]
            if terminal == "submit_guide_selection":
                packet = json.loads(prompt["conversation"][0]["content"])
                if packet["subject"]["kind"] == "instance":
                    return 10_000_000
            return 100

        client.input_counter = CodexInputCounter(estimated_size)
        return client, ledger, runner

    monkeypatch.setattr(guide_catalog_fixture, "CodexCampaignLedger", campaign_ledger)
    monkeypatch.setattr(guide_catalog_fixture, "_client", client_stopping_before_instance_selector)
    parent = guide_catalog_fixture.complete_pair(tmp_path / "parent", monkeypatch)
    parent.ledger.close_run(parent.directory.name, status="incomplete")
    monkeypatch.setattr(guide_catalog_fixture, "_client", original_client)
    parent.campaign_root = campaign_root
    return parent


def frozen_files(directory):
    return {str(path.relative_to(directory)): sha256(path.read_bytes()).hexdigest()
            for path in directory.rglob("*") if path.is_file()}


def test_stopped_selector_has_authenticated_complete_entries_without_a_selection(selector_stopped_pair, tmp_path):
    from pipeline.research.guide_correction_inputs import load_parent_inputs

    parent = selector_stopped_pair
    before = frozen_files(parent.directory)
    ledger_before = parent.ledger.path.read_bytes()
    page = parent.directory / "editorial/instance-school"
    assert (page / "guide-roster-floor.json").is_file()
    assert (page / "guide-cast-research.json").is_file()
    assert (page / "guide-entries.json").is_file()
    assert not (page / "guide-entry-selection.json").exists()
    assert not (parent.directory / "guides/instance-school/revision-0/page.json").exists()
    failed = json.loads((page / "guide-entry-selection-failed.json").read_bytes())
    assert failed["stop_kind"] == "context"
    assert any("input ceiling" in item for item in parent.report["pages"]["instance-school"]["blockers"])
    loaded = load_parent_inputs(parent.directory, "instance-school", seed_root=tmp_path / "accepted-owner-seed")
    loaded.owner_inputs.validate()
    assert loaded.owner_inputs.selection is None
    assert loaded.owner_inputs.selection_proposal is None
    assert loaded.owner_inputs.entries.cast.inventory.actors
    assert len(loaded.owner_inputs.entries.cast.actors) == 1
    assert loaded.owner_inputs.entries.cast.actors[0].proposal.candidate.observed_name == "Captain Rook"
    assert loaded.owner_inputs.provenance.producers.entries.path.endswith("guide-entries.json")
    assert parent.ledger.path.read_bytes() == ledger_before
    assert frozen_files(parent.directory) == before


def test_first_selection_resume_runs_full_downstream_and_cold_reloads(selector_stopped_pair, tmp_path, monkeypatch):
    from guide_catalog_fixture import PairRunner
    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
    from pipeline.research.guide_selection_resume import (
        SelectionResumeRequest,
        SelectionResumeReview,
        execute_selection_resume,
        load_selection_resume,
        selection_resume_request_scope,
    )
    from pipeline.research.results import read_research_result
    from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest

    parent = selector_stopped_pair
    before = frozen_files(parent.directory)
    old_ledger = json.loads(parent.ledger.path.read_bytes())
    seed = tmp_path / "resume-seed"
    loaded = load_selection_resume(parent.directory, "instance-school", seed_root=seed)
    child_id = "research-codex-independent-selector-resume"
    allocation = entry_prefix_allocation(loaded, parent.ledger.path, child_run_id=child_id)
    configuration = deepcopy(json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"]["configuration"])
    configuration.update(allocation["remaining"])
    executable = tmp_path / "parent/codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    runner = PairRunner()
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort,
        timeout_seconds=settings.request_timeout_seconds, input_counter=CodexTokenEstimate(settings.model),
        max_input_tokens=configuration["max_input_tokens"], max_output_tokens=configuration["max_output_tokens"])
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=old_ledger["campaign_id"], campaign_max_calls=old_ledger["max_calls"],
        campaign_max_tokens=old_ledger["max_tokens"], configuration=configuration,
        profile=execution_profile(client), absolute_deadline_unix=time.time() + 120)
    authorization = tmp_path / "authorization"

    def authorize(name, value):
        return save_binding(authorization, name, value).model_copy(update={"root_id": "authorization"})

    approval = authorize("cycle-approval.json", {
        "schema_version": "owner_cycle_design_authorization.v1",
        "scope": "current editorial/completeness/recovery cycle only",
        "publication_approval": False, "retained_restrictions": ["preserve evidence and accounting"]})
    request = SelectionResumeRequest(parent_manifest=loaded.parent_manifest, page_id=loaded.page_id,
        owner_snapshot_sha256=loaded.owner_inputs.snapshot_sha256,
        source_bindings_sha256=digest(loaded.source_bindings.model_dump(mode="json")),
        owner_approval=approval, independent_review=approval, execution=execution)
    review = SelectionResumeReview(request_scope_sha256=selection_resume_request_scope(request),
        reviewer_id="independent-recovery-test", approved=True,
        reason="The exact accepted native owner resumes its unfinished initial selection, without renewed research allowances.")
    request = request.model_copy(update={"independent_review": authorize("independent-review.json", review.model_dump(mode="json"))})
    request_path = authorization / "request.json"
    request_path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    result = execute_selection_resume(request_path, parent.directory, seed, settings=settings,
        campaign_root=parent.campaign_root)
    assert result.report["complete"], result.report
    assert result.report["normal_discovery_run"] is False
    assert result.report["initial_research_rerun"] is False
    assert read_research_result(tmp_path / child_id).report == result.report
    assert set(result.report["pages"]) == {"instance-school"}
    assert runner.calls[0] == "submit_guide_selection"
    assert not {"submit_guide_research", "submit_boundary_check", "submit_reconciled_research", "submit_entry_sources",
                "submit_roster_floor", "submit_cast_research"} & set(runner.calls)
    assert runner.calls.count("submit_guide_plan") == 1
    assert runner.calls.count("submit_guide_draft") == 1
    assert runner.calls.count("submit_guide_source_review") == 1
    assert runner.calls.count("submit_guide_reader_review") == 6
    cold = load_parent_inputs(tmp_path / child_id, "instance-school", seed_root=tmp_path / "cold-resume-seed")
    cold.owner_inputs.validate()
    producers = cold.owner_inputs.provenance.producers
    assert producers.entries.root_id == loaded.owner_inputs.provenance.producers.entries.root_id
    assert producers.entries == loaded.owner_inputs.provenance.producers.entries
    assert producers.cast == loaded.owner_inputs.provenance.producers.cast
    assert producers.roster_floor == loaded.owner_inputs.provenance.producers.roster_floor
    assert producers.selection.root_id != producers.entries.root_id
    assert cold.owner_inputs.entries == loaded.owner_inputs.entries
    assert cold.bound_prose.plan_sha256 == cold.prepared_plan.plan_sha256
    # A future correction must authenticate this compact native selector as a
    # predecessor against the complete inherited entry owner, not compare the
    # two intentionally different transport encodings as though they were facts.
    from pipeline.research.guide_owner_inputs import prepare_selection_continuation
    from pipeline.research.guide_selection_proposals import SelectionPredecessor

    predecessor = SelectionPredecessor(proposal=producers.selection_proposal,
        entries=producers.entries, selection=producers.selection)
    adapter, context = prepare_selection_continuation(cold.owner_inputs,
        predecessor=predecessor, child_guides=cold.child_guides)
    assert adapter is not None and context["editable_sections"] == []
    ledger = json.loads(parent.ledger.path.read_bytes())
    assert all(ledger["operations"][key] == value for key, value in old_ledger["operations"].items())
    assert ledger["shared_allocations"][loaded.parent_manifest.raw_sha256]["members"] == sorted([parent.directory.name, child_id])
    assert frozen_files(parent.directory) == before
    before_retry = len(runner.dispatches)
    with pytest.raises(ResearchRuntimeError, match="terminal"):
        execute_selection_resume(request_path, parent.directory, seed, settings=settings, campaign_root=parent.campaign_root)
    assert len(runner.dispatches) == before_retry
